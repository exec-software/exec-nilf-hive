"""Walk bounded RIFF chunk lists and locate interleaved integer PCM frames."""

from dataclasses import dataclass
import struct

_FORM = struct.Struct("<4sI4s")
_CHUNK = struct.Struct("<4sI")
_PCM = struct.Struct("<HHIIHH")
_MAX_CHUNKS = 1_000_000


def form_end(reader, form):
    """Check the complete outer envelope before following any child offsets."""
    if reader.size < _FORM.size:
        raise ValueError("truncated RIFF header")
    magic, size, kind = _FORM.unpack(reader.read(0, _FORM.size))
    if magic != b"RIFF" or kind != form or size + 8 != reader.size or size % 2:
        raise ValueError("unexpected RIFF form or length")
    return reader.size


def chunks(reader, start, end):
    """Yield tag, body offset and unpadded length for one level of RIFF children."""
    if not 0 <= start <= end <= reader.size or start % 2 or end % 2:
        raise ValueError("invalid RIFF chunk bounds")
    count = 0
    while start < end:
        count += 1
        if count > _MAX_CHUNKS or end - start < _CHUNK.size:
            raise ValueError("invalid RIFF chunk list")
        tag, size = _CHUNK.unpack(reader.read(start, _CHUNK.size))
        body = start + _CHUNK.size
        # A child excludes its word-alignment pad from its size. Its parent includes it.
        start = body + size + (size & 1)
        if start > end:
            raise ValueError("RIFF child extends beyond its parent")
        yield tag, body, size


@dataclass(frozen=True)
class WaveLayout:
    channels: int
    rate: int
    bits: int
    frames: int
    offset: int


def parse_wav(reader):
    """Index a PCM WAVE file from its headers, without reading any sample bytes."""
    end = form_end(reader, b"WAVE")
    fmt = audio = None
    for number, (tag, offset, size) in enumerate(chunks(reader, _FORM.size, end), 1):
        if number > 16384:  # Same chunk budget as nil.std.audio.inspect_pcm_wav.
            raise ValueError("too many WAV chunks")
        if tag == b"fmt ":
            if fmt is not None or size not in (16, 18):
                raise ValueError("expected a single PCM format chunk")
            header = reader.read(offset, size)
            if size == 18 and header[16:] != b"\0\0":
                raise ValueError("unexpected PCM format extension")
            fmt = _PCM.unpack_from(header)
        elif tag == b"data":
            if fmt is None or audio is not None or not size:
                raise ValueError("expected one nonempty WAV data chunk after the format")
            audio = offset, size

    if fmt is None or audio is None:
        raise ValueError("missing WAV format or data")
    encoding, channels, rate, byte_rate, alignment, bits = fmt
    if encoding != 1 or bits not in (8, 16, 24, 32):
        raise ValueError("expected 8, 16, 24 or 32-bit integer PCM")
    if not channels or not rate or alignment != channels * (bits // 8) or byte_rate != rate * alignment:
        raise ValueError("invalid PCM channel layout or rate")
    offset, size = audio
    if size % alignment:
        raise ValueError("incomplete PCM sample frame")
    return WaveLayout(channels, rate, bits, size // alignment, offset)
