"""Locate signed PCM in AIFF or AIFF-C using only the container headers."""

from dataclasses import dataclass
import struct

_FORM = struct.Struct(">4sI4s")
_CHUNK = struct.Struct(">4sI")
_COMMON = struct.Struct(">hIhHQ")
_SOUND = struct.Struct(">II")
_MAX_CHUNKS = 16384
_VERSION = b"\xa2\x80\x51\x40"  # AIFF-C version 1


@dataclass(frozen=True)
class AiffLayout:
    channels: int
    rate: int
    bits: int
    frames: int
    offset: int
    order: str
    format: str


def _rate(exponent, significand):
    # The extended-precision rate includes an explicit integer bit. Decode
    # exactly so a fractional value cannot round to a supported 32-bit rate.
    power = exponent - 16383
    if not 0 <= power < 32 or significand < 1 << 63:
        raise ValueError("invalid AIFF sample rate")
    rate, fraction = divmod(significand, 1 << (63 - power))
    if fraction:
        raise ValueError("expected an integral AIFF sample rate")
    return rate


def _common(reader, offset, size, aifc):
    if (aifc and not 24 <= size <= 278) or (not aifc and size != _COMMON.size):
        raise ValueError("invalid AIFF common chunk length")
    body = reader.read(offset, size)
    channels, frames, bits, exponent, significand = _COMMON.unpack_from(body)
    if channels <= 0 or not frames or bits not in (8, 16, 24, 32):
        raise ValueError("expected nonempty 8, 16, 24 or 32-bit AIFF PCM")
    order = "big"
    if aifc:
        encoding, name_size = body[18:22], body[22]
        # The count byte and name form an even-sized, padded Pascal string.
        name_end = 23 + name_size
        if size != name_end + name_end % 2 or (name_end % 2 and body[-1]):
            raise ValueError("invalid AIFF-C compression name")
        if encoding == b"sowt" and bits == 16:
            order = "little"
        elif encoding != b"NONE":
            raise ValueError("expected AIFF-C NONE or 16-bit sowt PCM")
    return channels, _rate(exponent, significand), bits, frames, order


def parse_aiff(reader):
    """Check the FORM envelope, then index one interleaved sound data chunk."""
    if reader.size < _FORM.size:
        raise ValueError("truncated AIFF header")
    tag, length, kind = _FORM.unpack(reader.read(0, _FORM.size))
    if tag != b"FORM" or kind not in (b"AIFF", b"AIFC") or length + 8 != reader.size or length % 2:
        raise ValueError("unexpected AIFF form or length")

    aifc = kind == b"AIFC"
    version = False
    common = sound = None
    cursor = _FORM.size
    count = 0
    while cursor < reader.size:
        count += 1
        if count > _MAX_CHUNKS or reader.size - cursor < _CHUNK.size:
            raise ValueError("invalid AIFF chunk list")
        tag, size = _CHUNK.unpack(reader.read(cursor, _CHUNK.size))
        body = cursor + _CHUNK.size
        cursor = body + size + size % 2
        if cursor > reader.size:
            raise ValueError("AIFF child extends beyond its parent")
        if tag == b"COMM":
            if common is not None:
                raise ValueError("duplicate AIFF common chunk")
            common = _common(reader, body, size, aifc)
        elif tag == b"FVER":
            if not aifc or version or size != 4 or reader.read(body, size) != _VERSION:
                raise ValueError("invalid AIFF-C version chunk")
            version = True
        elif tag == b"SSND":
            if sound is not None or size < _SOUND.size:
                raise ValueError("expected one AIFF sound data chunk")
            skip, block = _SOUND.unpack(reader.read(body, _SOUND.size))
            sound = body + _SOUND.size + skip, size - _SOUND.size - skip, block

    if common is None or sound is None or aifc != version:
        raise ValueError("missing required AIFF chunk")
    channels, rate, bits, frames, order = common
    offset, available, block = sound
    expected = channels * frames * (bits // 8)
    # Some writers count the final zero pad of an odd SSND inside ckSize.
    # A block-aligned file can instead end on its next block boundary.
    if available != expected:
        if block:
            valid = available == expected + (-expected % block)
        else:
            valid = (available == expected + 1 and (offset + expected) % 2
                     and reader.read(offset + expected, 1) == b"\0")
        if not valid:
            raise ValueError("AIFF frame count disagrees with sound data")
    return AiffLayout(channels, rate, bits, frames, offset, order, "aifc" if aifc else "aiff")
