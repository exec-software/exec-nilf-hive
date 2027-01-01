"""Inspect, edit and replay PCM samples, AVI pixels or packed record fields in HVA1."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from functools import cached_property, lru_cache
import json
from pathlib import Path
import re
import sys

from ._avi import parse_avi, video_headers
from ._riff import parse_wav
from .archive import DataArchive, _SEGMENT, pack_chunks
from .data import DataGraph, _DIM, _MAX, _PAGE, _index, _publish


@dataclass(frozen=True)
class _Scalar:
    name: str
    width: int
    signed: bool = False
    order: str = "little"

    def decode(self, raw):
        if self.name == "bgr24":
            return raw[::-1].hex()
        return int.from_bytes(raw, self.order, signed=self.signed)

    def encode(self, value):
        if self.name == "bgr24":
            if not isinstance(value, str) or not re.fullmatch("[0-9a-fA-F]{6}", value):
                raise ValueError("expected six RGB hex digits")
            return bytes.fromhex(value)[::-1]
        if type(value) is not int:
            raise TypeError("expected an integer field value")
        try:
            return value.to_bytes(self.width, self.order, signed=self.signed)
        except OverflowError as exc:
            raise ValueError(f"value outside {self.name}") from exc


_TYPES = {"bgr24": _Scalar("bgr24", 3)}
for _prefix in ("u", "i"):
    for _bits in (8, 16, 24, 32, 64):
        _orders = ("",) if _bits == 8 else ("le", "be")
        for _endian in _orders:
            _name = f"{_prefix}{_bits}{_endian}"
            _TYPES[_name] = _Scalar(_name, _bits // 8, _prefix == "i",
                                    "big" if _endian == "be" else "little")


@lru_cache(maxsize=32)
def _layout(layout):
    """A host-supplied, packed record schema. No eval, pointers or implicit padding."""
    if not isinstance(layout, str) or not 1 <= len(layout) <= 4096:
        raise ValueError("expected a record layout of at most 4096 characters")
    fields = {}
    stride = 0
    for item in layout.split(","):
        name, _, kind = item.partition(":")
        if not re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,63}", name) or name in fields:
            raise ValueError("expected unique field names of 1 to 64 ASCII identifier characters")
        if kind not in _TYPES:
            raise ValueError("expected a fixed-width integer type or bgr24")
        codec = _TYPES[kind]
        fields[name] = (stride, codec)
        stride += codec.width
    return stride, fields


def pack_video(frames, output, *, count, fps):
    """Stream equally sized HVD1 image graphs to a new uncompressed AVI archive."""
    frames = iter(frames)
    first = next(frames, None)
    if not isinstance(first, DataGraph) or first.kind != "bgr24":
        raise ValueError("expected at least one BGR24 frame")
    width, height = first.width, first.height
    total, prefix, header, stride, index = video_headers(width, height, count, fps)
    pad = bytes(stride - width * 3)

    def video():
        yield prefix
        for i in range(count):
            graph = first if i == 0 else next(frames, None)
            if (not isinstance(graph, DataGraph) or graph.kind != "bgr24"
                    or (graph.width, graph.height) != (width, height)):
                raise ValueError(f"missing or incompatible frame {i}")
            yield header
            if pad:
                yield b"".join(graph.span(y) + pad for y in range(height))
            else:
                yield graph.raw()
        for _ in frames:
            raise ValueError("more frames than declared")
        yield index

    return pack_chunks(video(), output, size=total)


class AssetView:
    """Reuse the parsed layout and at most two verified leaves of an open DataArchive."""

    def __init__(self, archive):
        self.archive = archive
        self.size = archive.size
        self._segment = lru_cache(maxsize=2)(archive.segment)

    def read(self, offset, length):
        """Return bytes from the checked two-segment window."""
        _index(length, _MAX + 1, "length")
        end = self.archive._range(offset, length)
        return b"".join(self.archive._chunks(offset, end, segment=self._segment))

    @cached_property
    def wav(self):
        return parse_wav(self)

    @cached_property
    def avi(self):
        return parse_avi(self)

    def sample(self, frame, channel):
        """Select one integer PCM value. Both coordinates are zero based."""
        wav = self.wav
        _index(frame, wav.frames, "sample frame")
        _index(channel, wav.channels, "channel")
        codec = _TYPES["u8" if wav.bits == 8 else f"i{wav.bits}le"]
        pos = wav.offset + (frame * wav.channels + channel) * codec.width
        return Selection(self, pos, codec, dict(kind="sample", frame=frame, channel=channel),
                         dict(rate=wav.rate, channels=wav.channels, frames=wav.frames))

    def pixel(self, frame, x, y):
        """Select a displayed RGB pixel from a padded top-down or bottom-up DIB."""
        avi = self.avi
        _index(frame, len(avi.offsets), "frame")
        _index(x, avi.width, "x")
        _index(y, avi.height, "y")
        row = y if avi.top_down else avi.height - 1 - y
        pos = avi.offsets[frame] + row * avi.stride + x * 3
        return Selection(self, pos, _TYPES["bgr24"], dict(kind="pixel", frame=frame, x=x, y=y),
                         dict(width=avi.width, height=avi.height, frames=len(avi.offsets),
                              fps_num=avi.fps_num, fps_den=avi.fps_den))

    def frame(self, index):
        """Materialize one displayed AVI frame as an ordinary HVD1 image."""
        avi = self.avi
        _index(index, len(avi.offsets), "frame")
        width = 3 * avi.width
        if max(avi.width, avi.height) > _DIM or width * avi.height > _MAX:
            raise ValueError("frame exceeds the HVD1 raster limit")
        order = range(avi.height) if avi.top_down else reversed(range(avi.height))
        rows = (self.read(avi.offsets[index] + y * avi.stride, width) for y in order)
        return DataGraph.bgr24(avi.width, avi.height, b"".join(rows))

    def field(self, layout, record, name, *, start=0):
        """Select one field from complete packed records following an optional prefix."""
        _index(start, self.size + 1, "start")
        stride, fields = _layout(layout)
        count, tail = divmod(self.size - start, stride)
        if tail:
            raise ValueError("incomplete final record")
        _index(record, count, "record")
        if name not in fields:
            raise ValueError("unknown record field")
        offset, codec = fields[name]
        return Selection(self, start + record * stride + offset, codec,
                         dict(kind="field", layout=layout, record=record, name=name, start=start),
                         dict(stride=stride, records=count))


@dataclass(frozen=True)
class Selection:
    """One scalar bound to a logical coordinate in an approved archive revision."""

    view: AssetView
    offset: int
    codec: _Scalar
    selector: dict
    layout: dict

    @property
    def raw(self):
        return self.view.read(self.offset, self.codec.width)

    @property
    def value(self):
        return self.codec.decode(self.raw)

    def describe(self):
        """Follow every fragment. A scalar can cross pages or even HVD1 graphs."""
        pos, end = self.offset, self.offset + self.codec.width
        locations = []
        while pos < end:
            index, within = divmod(pos, _SEGMENT)
            graph = self.view._segment(index)
            node = self.view.archive._location(index, within, graph)
            length = min(end - pos, _PAGE - within % _PAGE)
            locations.append(dict(offset=pos, length=length, segment=index, within=within,
                                  page=node["page"]["span"], payload=node["page"]["payload"],
                                  wire_byte=node["wire_byte"], sha256=graph.sha256))
            pos += length
        raw = self.raw
        return dict(schema="hive.selection.v1", root_sha256=self.view.archive.root_sha256,
                    selector=self.selector, layout=self.layout, offset=self.offset,
                    type=self.codec.name, value=self.codec.decode(raw), hex=raw.hex(), locations=locations)

    def replace(self, output, value):
        """Write a new archive. Only the selected scalar's bytes may change."""
        data = self.codec.encode(value)
        receipt = self.view.archive.replace(output, self.offset, data)
        return dict(receipt, selector=self.selector, offset=self.offset, type=self.codec.name,
                    before=self.value, after=self.codec.decode(data))

    def replay(self, other):
        """Observe a fixed-layout change in one NIL process with stale pin and restore."""
        from ._view_probe import replay
        if (self.selector != other.selector or self.layout != other.layout
                or self.offset != other.offset or self.codec != other.codec):
            raise ValueError("replay requires the same selector and physical layout")
        if self.raw == other.raw:
            raise ValueError("selected value did not change")
        return replay(self, other)


def _select(view, args):
    if args.field:
        if not args.layout:
            raise ValueError("--field requires --layout")
        index, name = args.field
        return view.field(args.layout, int(index), name, start=args.start)
    if args.layout is not None or args.start:
        raise ValueError("--layout and --start require --field")
    if args.sample:
        return view.sample(*args.sample)
    return view.pixel(*args.pixel)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("inspect", "replace", "replay", "frame"):
        cmd = commands.add_parser(action)
        cmd.add_argument("source", type=Path)
        cmd.add_argument("--expect-root", required=action != "inspect", help="trusted archive root SHA-256")
        if action in ("replace", "frame"):
            cmd.add_argument("-o", "--output", type=Path, required=True, help="new file")
        if action == "frame":
            cmd.add_argument("--frame", type=int, required=True)
            cmd.add_argument("--format", choices=("hvd", "png", "tga"), required=True)
            continue
        query = cmd.add_mutually_exclusive_group(required=True)
        query.add_argument("--pixel", type=int, nargs=3, metavar=("FRAME", "X", "Y"))
        query.add_argument("--sample", type=int, nargs=2, metavar=("FRAME", "CHANNEL"))
        query.add_argument("--field", nargs=2, metavar=("RECORD", "NAME"))
        cmd.add_argument("--layout", help="packed fields, e.g. tick:u32le,x:i16le,y:i16le")
        cmd.add_argument("--start", type=int, default=0, help="bytes before the first record")
        if action == "replace":
            cmd.add_argument("--value", required=True, help="decimal integer or six RGB hex digits")
        if action == "replay":
            cmd.add_argument("other", type=Path)
            cmd.add_argument("--expect-other", required=True, help="trusted second archive root SHA-256")
    args = parser.parse_args(argv)
    try:
        with DataArchive.open(args.source, expected=args.expect_root) as source:
            view = AssetView(source)
            if args.action == "frame":
                graph = view.frame(args.frame)
                render = {"png": graph.png, "tga": graph.tga, "hvd": lambda: bytes(graph)}
                path = _publish(args.output, render[args.format]())
                result = dict(graph.summary(), root_sha256=source.root_sha256, frame=args.frame,
                              format=args.format, saved=str(path))
            else:
                selection = _select(view, args)
                if args.action == "inspect":
                    result = selection.describe()
                elif args.action == "replace":
                    value = args.value if selection.codec.name == "bgr24" else int(args.value)
                    result = selection.replace(args.output, value)
                else:
                    with DataArchive.open(args.other, expected=args.expect_other) as other:
                        result = selection.replay(_select(AssetView(other), args))
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (OSError, ValueError, TypeError, ImportError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
