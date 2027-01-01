"""Locate Unicode scalar ranges in an open archive without flattening its text."""

from array import array
from bisect import bisect_right
import codecs
from dataclasses import dataclass
from functools import cached_property, lru_cache
import re

from .data import _index

_BLOCK = 1 << 20
_STRIDE = 1024
_BREAK = re.compile(r"\r\n|[\r\n]")
_BOMS = ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
         (codecs.BOM_UTF16_BE, "utf-16-be"))


@dataclass(frozen=True)
class TextCodec:
    name: str
    width: int

    def decode(self, raw):
        return raw.decode(self.name)

    def encode(self, text):
        if not isinstance(text, str) or not 1 <= len(text) <= 1024 or _BREAK.search(text):
            raise ValueError("expected 1..1024 Unicode scalars on one line")
        return text.encode(self.name)


class _Block:
    """A complete run of scalars. Never split CRLF or a surrogate pair."""

    def __init__(self, data, encoding, final):
        decoder = codecs.getincrementaldecoder(encoding)()
        self.text = decoder.decode(data, final=final)
        self.length = len(data) - len(decoder.getstate()[0])
        if not final and self.text.endswith("\r"):
            self.text = self.text[:-1]
            self.length -= len("\r".encode(encoding))
        self.encoding = encoding

    def advance(self, line, column, offset):
        text = self.text
        breaks = text.count("\r") + text.count("\n") - text.count("\r\n")
        last = max(text.rfind("\r"), text.rfind("\n"))
        column = len(text) - last - 1 if breaks else column + len(text)
        return line + breaks, column, offset + self.length

    @cached_property
    def starts(self):
        return array("I", (match.end() for match in _BREAK.finditer(self.text)))

    @cached_property
    def byte_offsets(self):
        offsets = array("I", [0])
        for pos in range(0, len(self.text), _STRIDE):
            width = len(self.text[pos:pos + _STRIDE].encode(self.encoding))
            offsets.append(offsets[-1] + width)
        return offsets

    def offset(self, pos):
        if self.encoding == "utf-8" and self.text.isascii():
            return pos
        block = pos // _STRIDE
        return self.byte_offsets[block] + len(self.text[block * _STRIDE:pos].encode(self.encoding))

    def position(self, offset):
        """Count scalars ending before this byte, including within a multibyte scalar."""
        if self.encoding == "utf-8" and self.text.isascii():
            return offset
        block = bisect_right(self.byte_offsets, offset) - 1
        start = block * _STRIDE
        data = self.text[start:start + _STRIDE].encode(self.encoding)
        # A prefix ending inside a scalar leaves the incomplete bytes in the decoder.
        decoder = codecs.getincrementaldecoder(self.encoding)()
        return start + len(decoder.decode(data[:offset - self.byte_offsets[block]], final=False))


class TextIndex:
    """Sparse line/column checkpoints with two decoded blocks, scoped to one view."""

    def __init__(self, view):
        header = view.read(0, min(view.size, 3))
        bom, self.encoding = next(((b, e) for b, e in _BOMS if header.startswith(b)), (b"", "utf-8"))
        self.bom = len(bom)
        self._view = view
        self._checkpoints = [(0, 0, self.bom)]
        self._block_offsets = array("Q", [self.bom])

        # A cached bound method would keep its own index and blocks alive.
        encoding = self.encoding

        @lru_cache(maxsize=2)
        def read(offset):
            length = min(_BLOCK, view.size - offset)
            return _Block(view.read(offset, length), encoding, offset + length == view.size)

        self._block = read

    def _advance(self):
        point = self._checkpoints[-1]
        block = self._block(point[2])
        self._checkpoints.append(block.advance(*point))
        self._block_offsets.append(self._checkpoints[-1][2])
        return block

    def validate(self):
        """Require well-formed text even in the portion past the selected range."""
        while self._checkpoints[-1][2] < self._view.size:
            self._advance()

    def at(self, offset):
        """Return the containing scalar's coordinates, or None for a BOM or line break."""
        _index(offset, self._view.size, "offset")
        if offset < self.bom:
            return None
        while self._block_offsets[-1] <= offset:
            self._advance()
        row, col, start = self._checkpoints[bisect_right(self._block_offsets, offset) - 1]
        block = self._block(start)
        pos = block.position(offset - start)
        if block.text[pos] in "\r\n":
            return None
        relative = bisect_right(block.starts, pos)
        column = pos - block.starts[relative - 1] if relative else col + pos
        return row + relative, column

    def locate(self, line, column, count):
        for value, label in ((line, "line"), (column, "column")):
            _index(value, self._view.size + 1, label)
        _index(count, 1025, "count")
        if not count:
            raise ValueError("expected a nonempty text selection")
        key = (line, column, self._view.size)
        while self._checkpoints[-1] <= key and self._checkpoints[-1][2] < self._view.size:
            self._advance()
        row, col, offset = self._checkpoints[bisect_right(self._checkpoints, key) - 1]
        if offset == self._view.size:
            raise ValueError("text position past the last scalar")
        block = self._block(offset)
        relative = line - row
        start = block.starts[relative - 1] if relative else 0
        pos = start + column - (0 if relative else col)
        # An oversized column must not silently spill into the following line.
        if relative < len(block.starts) and pos >= block.starts[relative]:
            raise ValueError("text column past the end of its line")
        text = block.text[pos:pos + count]
        if len(text) < count and pos + len(text) == len(block.text) and offset + block.length < self._view.size:
            text += self._block(offset + block.length).text[:count - len(text)]
        if len(text) != count or _BREAK.search(text):
            raise ValueError("text range crosses a line ending or end of input")
        return offset + block.offset(pos), TextCodec(self.encoding, len(text.encode(self.encoding)))
