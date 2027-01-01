"""Index 8-bit YUV4MPEG2 planes without decoding or resampling a frame."""

from dataclasses import dataclass

from .data import _DIM, _index

_MAX_FRAMES = 65536
_CHROMA = {"420", "420jpeg", "420mpeg2", "420paldv", "422", "444", "mono"}


def _chroma_size(width, height, chroma):
    if chroma == "mono":
        return 0, 0
    # Subsampled planes round up for the last unpaired column or row.
    return (width if chroma == "444" else (width + 1) // 2,
            (height + 1) // 2 if chroma.startswith("420") else height)


@dataclass(frozen=True)
class Y4mLayout:
    width: int
    height: int
    fps_num: int
    fps_den: int
    offsets: tuple
    chroma: str

    def dimensions(self, plane):
        """Return the stored dimensions of one plane, in that plane's coordinates."""
        if plane == "Y":
            return self.width, self.height
        if plane not in ("U", "V") or self.chroma == "mono":
            raise ValueError("missing or unknown Y4M plane")
        return _chroma_size(self.width, self.height, self.chroma)

    def plane(self, frame, plane, x, y):
        """Locate one byte in the contiguous Y, U and V planes of a frame."""
        _index(frame, len(self.offsets), "frame")
        width, height = self.dimensions(plane)
        _index(x, width, "x")
        _index(y, height, "y")
        offset = self.offsets[frame] + y * width + x
        if plane != "Y":
            offset += self.width * self.height
        if plane == "V":
            offset += width * height
        return offset


def _header(reader, pos, marker, limit):
    """Read a bounded ASCII line. The usual FRAME newline takes just one read."""
    stop = min(reader.size, pos + limit)
    size = len(marker) + 1
    if stop - pos < size:
        raise ValueError("truncated Y4M header")
    prefix = reader.read(pos, size)
    pos += size
    if prefix == marker + b"\n":
        return pos, []
    if prefix != marker + b" ":
        raise ValueError("unexpected Y4M header")
    # Stop exactly at the newline, even if the next byte is in another leaf.
    line = bytearray()
    while pos < stop:
        byte = reader.read(pos, 1)
        pos += 1
        if byte == b"\n":
            fields = line.decode("ascii").split(" ")
            if not all(len(tag) >= 2 and tag.isprintable() for tag in fields):
                raise ValueError("invalid Y4M header field")
            return pos, fields
        line.extend(byte)
    raise ValueError("truncated or oversized Y4M header")


def _positive(value, maximum):
    if not (1 <= len(value) <= 10 and value.isdecimal() and 1 <= int(value) <= maximum):
        raise ValueError("invalid Y4M dimension or ratio")
    return int(value)


def _ratio(value):
    num, _, den = value.partition(":")
    return _positive(num, 0x7fffffff), _positive(den, 0x7fffffff)


def parse_y4m(reader):
    """Walk fixed-rate Y4M headers, skipping each complete 8-bit planar payload."""
    pos, tags = _header(reader, 0, b"YUV4MPEG2", 1024)
    fields = {}
    alternate = None
    for tag in tags:
        key, value = tag[0], tag[1:]
        if key == "X":
            if tag.startswith("XYSCSS="):
                if alternate is not None:
                    raise ValueError("duplicate Y4M chroma extension")
                alternate = tag[7:].lower()
            continue
        if key not in "WHFICA" or key in fields:
            raise ValueError("unknown or duplicate Y4M field")
        fields[key] = value
    width = _positive(fields.get("W", ""), _DIM)
    height = _positive(fields.get("H", ""), _DIM)
    rate, scale = _ratio(fields.get("F", ""))
    if fields.get("I", "?") not in ("p", "t", "b", "?"):
        raise ValueError("unsupported Y4M interlacing")
    if fields.get("A", "0:0") != "0:0":
        _ratio(fields["A"])
    chroma = fields.get("C")
    if chroma not in _CHROMA or alternate not in (None, chroma):
        raise ValueError("expected one explicit, consistent 8-bit Y4M chroma layout")
    cw, ch = _chroma_size(width, height, chroma)
    size = width * height + 2 * cw * ch
    offsets = []
    while pos < reader.size:
        if len(offsets) >= _MAX_FRAMES:
            raise ValueError("expected at most 65536 Y4M frames")
        pos, tags = _header(reader, pos, b"FRAME", 128)
        if any(not tag.startswith("X") or tag.startswith("XYSCSS=") for tag in tags):
            raise ValueError("unsupported Y4M frame parameters")
        if size > reader.size - pos:
            raise ValueError("truncated Y4M frame")
        offsets.append(pos)
        pos += size
    if not offsets:
        raise ValueError("missing Y4M frames")
    return Y4mLayout(width, height, rate, scale, tuple(offsets), chroma)
