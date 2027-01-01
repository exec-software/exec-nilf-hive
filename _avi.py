"""Locate uncompressed BGR24 frames without loading their pixel data."""

from dataclasses import dataclass
import struct

from ._riff import chunks, form_end

_MAX_FRAMES = 65536
_INDEX = struct.Struct("<4sIII")


@dataclass(frozen=True)
class AviLayout:
    width: int
    height: int
    fps_num: int
    fps_den: int
    offsets: tuple
    stride: int
    top_down: bool


def _parts(reader, start, end):
    for tag, pos, size in chunks(reader, start, end):
        if tag == b"JUNK":
            continue
        if tag == b"LIST":
            if size < 4:
                raise ValueError("truncated AVI list type")
            tag += reader.read(pos, 4)
            pos, size = pos + 4, size - 4
        yield tag, pos, size


def _take(parts, kind, length=None):
    tag, pos, size = next(parts, (None, 0, 0))
    if tag != kind or (length is not None and size != length):
        raise ValueError(f"expected AVI {kind!r} with the supported layout")
    return pos, size


def _headers(reader, start, end):
    parts = _parts(reader, start, end)
    pos, size = _take(parts, b"avih", 56)
    # AVIMAINHEADER and AVISTREAMHEADER fields exclude the RIFF chunk prefix.
    micros, flags, count, streams, width, height = struct.unpack(
        "<I8xII4xI4xII16x", reader.read(pos, size))
    if streams != 1 or not 1 <= count <= _MAX_FRAMES or not width or not height:
        raise ValueError("expected one nonempty AVI stream of at most 65536 frames")

    pos, size = _take(parts, b"LISTstrl")
    stream = _parts(reader, pos, pos + size)
    pos, size = _take(stream, b"strh", 56)
    kind, codec, options, initial, scale, rate, first, length, sample = struct.unpack(
        "<4s4sI4x5I8xI8x", reader.read(pos, size))
    if (kind != b"vids" or codec not in (b"DIB ", bytes(4)) or options or initial
            or first or sample or length != count or not scale or not rate):
        raise ValueError("expected a single fixed-rate AVI DIB video stream")
    if not micros or abs(micros * rate - 1_000_000 * scale) > rate:
        raise ValueError("inconsistent AVI frame rate")

    pos, size = _take(stream, b"strf", 40)
    header, w, h, planes, depth, compression, image_size, colors = struct.unpack(
        "<IiiHHII8xI4x", reader.read(pos, size))
    stride = (3 * width + 3) & ~3
    if (header != 40 or w != width or abs(h) != height or planes != 1 or depth != 24
            or compression or colors or image_size not in (0, stride * height)):
        raise ValueError("expected matching uncompressed 24-bit AVI frame dimensions")
    if next(stream, None) or next(parts, None):
        raise ValueError("unsupported additional AVI stream or format information")
    return width, height, rate, scale, stride, h < 0, count, flags


def _check_index(reader, pos, size, movi, frames, frame_size):
    if size != len(frames) * _INDEX.size:
        raise ValueError("incorrect AVI index length")
    entries = _INDEX.iter_unpack(reader.read(pos, size))
    # AVIOLDINDEX permits offsets relative to the movi type or the file.
    # Derive positions by walking the RIFF data, never by seeking to index claims.
    base = None
    for (tag, flags, offset, length), (actual, data) in zip(entries, frames):
        if base is None:
            base = data - 8 - offset
        if (base not in (0, movi) or offset + base != data - 8 or tag != actual
                or length != frame_size or flags not in (0, 0x10)):
            raise ValueError("AVI index disagrees with frame layout")


def parse_avi(reader):
    """Return direct frame offsets for one classic RIFF AVI video stream."""
    parts = (p for p in _parts(reader, 12, form_end(reader, b"AVI ")) if p[0] != b"LISTINFO")
    pos, size = _take(parts, b"LISThdrl")
    width, height, rate, scale, stride, top_down, count, flags = _headers(reader, pos, pos + size)
    start, size = _take(parts, b"LISTmovi")
    frame_size = height * stride
    frames = []
    for tag, pos, length in chunks(reader, start, start + size):
        # FFmpeg may label a raw BI_RGB frame 00dc. Require its exact padded size.
        if tag not in (b"00db", b"00dc") or length != frame_size or len(frames) >= count:
            raise ValueError("expected direct full-size AVI video frames")
        frames.append((tag, pos))
    if len(frames) != count:
        raise ValueError("incorrect AVI frame count")
    index = next(parts, None)
    if index:
        if index[0] != b"idx1" or next(parts, None):
            raise ValueError("unsupported trailing AVI chunks")
        _check_index(reader, index[1], index[2], start - 4, frames, frame_size)
    elif flags & 0x30:  # AVIF_HASINDEX or AVIF_MUSTUSEINDEX
        raise ValueError("missing declared AVI index")
    return AviLayout(width, height, rate, scale, tuple(pos for _, pos in frames), stride, top_down)


def video_headers(width, height, count, fps):
    """Canonical 24-bit top-down DIB, one full frame per 00db chunk."""
    if type(count) is not int or not 1 <= count <= _MAX_FRAMES:
        raise ValueError("expected 1 through 65536 video frames")
    if type(fps) is not int or not 1 <= fps <= 1000:
        raise ValueError("expected an integer frame rate in 1..1000")
    stride = (width * 3 + 3) & ~3
    size = stride * height
    length = count * (8 + size)
    # RIFF, hdrl, movi and idx1 headers take 232 bytes before their payloads.
    if 232 + length + count * _INDEX.size - 8 > 0xffffffff or (8 + size) * fps > 0xffffffff:
        raise ValueError("video exceeds classic AVI size or data-rate limits")

    def chunk(tag, data):
        return struct.pack("<4sI", tag, len(data)) + data

    main = struct.pack("<14I", (1_000_000 + fps // 2) // fps, (8 + size) * fps, 0,
                       0x10, count, 0, 1, size, width, height, 0, 0, 0, 0)
    stream = struct.pack("<4s4sIHH8I4h", b"vids", b"DIB ", 0, 0, 0, 0, 1, fps, 0, count,
                         size, 0xffffffff, 0, 0, 0, width, height)
    fmt = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 24, 0, size, 0, 0, 0, 0)
    tracks = chunk(b"LIST", b"strl" + chunk(b"strh", stream) + chunk(b"strf", fmt))
    headers = chunk(b"LIST", b"hdrl" + chunk(b"avih", main) + tracks)
    movie = struct.pack("<4sI4s", b"LIST", 4 + length, b"movi")
    index = chunk(b"idx1", b"".join(_INDEX.pack(b"00db", 0x10, 4 + i * (size + 8), size)
                                    for i in range(count)))
    total = 12 + len(headers) + len(movie) + length + len(index)
    prefix = struct.pack("<4sI4s", b"RIFF", total - 8, b"AVI ") + headers + movie
    return total, prefix, struct.pack("<4sI", b"00db", size), stride, index
