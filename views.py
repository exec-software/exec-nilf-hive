"""Inspect, edit and replay Unicode text, audio, video or packed fields in HVA1."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from dataclasses import dataclass
from functools import cached_property, lru_cache
import json
from pathlib import Path
import re
import sys
import weakref

from ._aiff import AiffLayout, parse_aiff
from ._text import TextCodec, TextIndex
from ._y4m import parse_y4m
from ._avi import parse_avi, video_headers
from ._riff import parse_wav
from .archive import DataArchive, _SEGMENT, pack_chunks
from .data import DataGraph, _DIM, _MAX, _PAGE, _index, _publish, _read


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

    @cached_property
    def audio(self):
        return parse_aiff(self) if self.read(0, min(4, self.size)) == b"FORM" else self.wav

    @cached_property
    def y4m(self):
        return parse_y4m(self)

    @cached_property
    def _text(self):
        # The view owns this index. Avoid retaining an obsolete revision.
        return TextIndex(weakref.proxy(self))

    def text(self, line, column, count=1):
        """Select Unicode scalars on one line. CR, LF and CRLF each end a line."""
        offset, codec = self._text.locate(line, column, count)
        return Selection(self, offset, codec, dict(kind="text", line=line, column=column, count=count),
                         dict(encoding=codec.name, bom_bytes=self._text.bom))

    @cached_property
    def video(self):
        return self.y4m if self.read(0, min(9, self.size)) == b"YUV4MPEG2" else self.avi

    def at(self, offset, kind, *, layout=None, start=0):
        """Resolve a byte to its containing scalar. Headers, separators and padding return None."""
        _index(offset, self.size, "offset")
        _index(start, self.size + 1, "start")
        if kind == "field":
            stride, fields = _layout(layout)
            if (self.size - start) % stride:
                raise ValueError("incomplete final record")
            if offset < start:
                return None
            record, within = divmod(offset - start, stride)
            for name, (pos, codec) in fields.items():
                if pos <= within < pos + codec.width:
                    return self.field(layout, record, name, start=start)
            raise AssertionError("unmapped packed field")
        if layout is not None or start:
            raise ValueError("layout and start require a field")
        if kind == "text":
            position = self._text.at(offset)
            return self.text(*position) if position is not None else None
        if kind == "sample":
            audio = self.audio
            sample = (offset - audio.offset) // (audio.bits // 8)
            frame, channel = divmod(sample, audio.channels)
            return self.sample(frame, channel) if 0 <= frame < audio.frames else None
        if kind not in ("pixel", "plane"):
            raise ValueError("expected text, sample, pixel, plane or field")
        clip = self.avi if kind == "pixel" else self.y4m
        frame = bisect_right(clip.offsets, offset) - 1
        if frame < 0:
            return None
        pos = offset - clip.offsets[frame]
        if kind == "pixel":
            row, column = divmod(pos, clip.stride)
            if row >= clip.height or column >= 3 * clip.width:
                return None
            y = row if clip.top_down else clip.height - 1 - row
            return self.pixel(frame, column // 3, y)
        for plane in ("Y",) if clip.chroma == "mono" else ("Y", "U", "V"):
            width, height = clip.dimensions(plane)
            if pos < width * height:
                return self.plane(frame, plane, pos % width, pos // width)
            pos -= width * height
        return None

    def audio_window(self, frame, audio):
        """Locate the sample instants in [frame, frame + 1) on tracks starting at zero."""
        video = self.video
        _index(frame, len(video.offsets), "frame")
        sound = audio.audio
        scale = sound.rate * video.fps_den

        def boundary(i):
            return (i * scale + video.fps_num - 1) // video.fps_num

        start, stop = boundary(frame), boundary(frame + 1)
        if stop > sound.frames:
            raise ValueError("audio ends before the requested video frame")
        return dict(schema="hive.audio-window.v1", video_root=self.archive.root_sha256,
                    audio_root=audio.archive.root_sha256, frame=frame, fps_num=video.fps_num,
                    fps_den=video.fps_den, rate=sound.rate, channels=sound.channels,
                    start=start, stop=stop)

    def plane(self, frame, plane, x, y):
        """Select a stored Y4M component at coordinates local to the requested plane."""
        clip = self.y4m
        offset = clip.plane(frame, plane, x, y)
        w, h = clip.dimensions(plane)
        return Selection(self, offset, _TYPES["u8"], dict(kind="plane", frame=frame, plane=plane, x=x, y=y),
                         dict(width=clip.width, height=clip.height, frames=len(clip.offsets),
                              fps_num=clip.fps_num, fps_den=clip.fps_den, chroma=clip.chroma,
                              plane_width=w, plane_height=h))

    def sample(self, frame, channel):
        """Select one integer PCM value. Both coordinates are zero based."""
        audio = self.audio
        _index(frame, audio.frames, "sample frame")
        _index(channel, audio.channels, "channel")
        layout = dict(rate=audio.rate, channels=audio.channels, frames=audio.frames)
        if isinstance(audio, AiffLayout):
            layout["format"] = audio.format
            order = "be" if audio.order == "big" else "le"
            codec = _TYPES["i8" if audio.bits == 8 else f"i{audio.bits}{order}"]
        else:
            codec = _TYPES["u8" if audio.bits == 8 else f"i{audio.bits}le"]
        pos = audio.offset + (frame * audio.channels + channel) * codec.width
        return Selection(self, pos, codec, dict(kind="sample", frame=frame, channel=channel), layout)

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
    """One typed selection bound to a logical coordinate in an approved archive revision."""

    view: AssetView
    offset: int
    codec: _Scalar | TextCodec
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
        """Write a new archive. A Unicode replacement may change its byte length."""
        data = self.codec.encode(value)
        before = self.value
        if isinstance(self.codec, TextCodec):
            if self.offset == 0 and value.startswith("\ufeff"):
                raise ValueError("a leading U+FEFF would change the text encoding signature")
            self.view._text.validate()
        receipt = self.view.archive.splice(output, self.offset, self.codec.width, data)
        if isinstance(self.codec, TextCodec):
            receipt["after_selector"] = dict(self.selector, count=len(value))
        return dict(receipt, selector=self.selector, offset=self.offset, type=self.codec.name,
                    before=before, after=self.codec.decode(data))

    def _check_pair(self, other):
        left, right = self.selector, other.selector
        if isinstance(self.codec, TextCodec) and isinstance(other.codec, TextCodec):
            left, right = dict(left, count=None), dict(right, count=None)
        elif self.codec != other.codec:
            raise ValueError("different selection types")
        if left != right or self.layout != other.layout:
            raise ValueError("expected the same logical selection and layout")

    def watch(self, other):
        """Compare actual values at the same logical coordinate across two revisions."""
        self._check_pair(other)
        before, after = self.describe(), other.describe()
        return dict(schema="hive.data-watch.v1", changed=before["hex"] != after["hex"],
                    moved=self.offset != other.offset, before=before, after=after)

    def replay(self, other):
        """Observe a change in one NIL process with stale pin and restore."""
        from ._view_probe import replay
        self._check_pair(other)
        if self.raw == other.raw:
            raise ValueError("selected value did not change")
        return replay(self, other)


def _select(view, args, *, other=False):
    if not args.text and (args.count is not None or getattr(args, "other_count", None) is not None):
        raise ValueError("--count and --other-count require --text")
    if args.field:
        if not args.layout:
            raise ValueError("--field requires --layout")
        index, name = args.field
        return view.field(args.layout, int(index), name, start=args.start)
    if args.layout is not None or args.start:
        raise ValueError("--layout and --start require --field")
    if args.text:
        count = args.other_count if other and args.other_count is not None else args.count
        return view.text(*args.text, 1 if count is None else count)
    if args.plane:
        frame, plane, x, y = args.plane
        return view.plane(int(frame), plane, int(x), int(y))
    if args.sample:
        return view.sample(*args.sample)
    return view.pixel(*args.pixel)


def _selectors(cmd):
    query = cmd.add_mutually_exclusive_group(required=True)
    query.add_argument("--text", type=int, nargs=2, metavar=("LINE", "COLUMN"))
    query.add_argument("--plane", nargs=4, metavar=("FRAME", "PLANE", "X", "Y"))
    cmd.add_argument("--count", type=int, help="number of Unicode scalars, default 1")
    query.add_argument("--pixel", type=int, nargs=3, metavar=("FRAME", "X", "Y"))
    query.add_argument("--sample", type=int, nargs=2, metavar=("FRAME", "CHANNEL"))
    query.add_argument("--field", nargs=2, metavar=("RECORD", "NAME"))
    cmd.add_argument("--layout", help="packed fields, e.g. tick:u32le,x:i16le,y:i16le")
    cmd.add_argument("--start", type=int, default=0, help="bytes before the first record")
    return query


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("inspect", "replace", "watch", "replay", "frame", "window", "at"):
        cmd = commands.add_parser(action)
        cmd.add_argument("source", type=Path)
        cmd.add_argument("--expect-root", required=action != "inspect", help="trusted archive root SHA-256")
        if action == "at":
            cmd.add_argument("--offset", type=int, required=True)
            cmd.add_argument("--kind", required=True, choices=("text", "sample", "pixel", "plane", "field"))
            cmd.add_argument("--layout")
            cmd.add_argument("--start", type=int, default=0)
            continue
        if action == "window":
            cmd.add_argument("--frame", type=int, required=True)
            cmd.add_argument("--audio", type=Path, required=True)
            cmd.add_argument("--expect-audio", required=True, help="trusted audio root SHA-256")
            continue
        if action in ("replace", "frame"):
            cmd.add_argument("-o", "--output", type=Path, required=True, help="new file")
        if action == "frame":
            cmd.add_argument("--frame", type=int, required=True)
            cmd.add_argument("--format", choices=("hvd", "png", "tga"), required=True)
            continue
        _selectors(cmd)
        if action == "replace":
            replacement = cmd.add_mutually_exclusive_group(required=True)
            replacement.add_argument("--value", help="text, decimal integer or six RGB hex digits")
            replacement.add_argument("--value-file", type=Path, help="literal UTF-8 text without trimming")
        if action in ("watch", "replay"):
            cmd.add_argument("--other-count", type=int, help="updated number of Unicode scalars")
            cmd.add_argument("other", type=Path)
            cmd.add_argument("--expect-other", required=True, help="trusted second archive root SHA-256")
    args = parser.parse_args(argv)
    try:
        with DataArchive.open(args.source, expected=args.expect_root) as source:
            view = AssetView(source)
            if args.action == "at":
                selection = view.at(args.offset, args.kind, layout=args.layout, start=args.start)
                result = dict(schema="hive.coordinate.v1", root_sha256=source.root_sha256,
                              offset=args.offset, kind=args.kind,
                              selection=selection.describe() if selection is not None else None)
            elif args.action == "window":
                with DataArchive.open(args.audio, expected=args.expect_audio) as audio:
                    result = view.audio_window(args.frame, AssetView(audio))
            elif args.action == "frame":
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
                    if args.value_file is not None:
                        if not args.text:
                            raise ValueError("--value-file requires --text")
                        value = _read(args.value_file, 4096).decode("utf-8")
                    elif args.text or selection.codec.name == "bgr24":
                        value = args.value
                    else:
                        value = int(args.value)
                    result = selection.replace(args.output, value)
                else:
                    with DataArchive.open(args.other, expected=args.expect_other) as other:
                        compare = selection.watch if args.action == "watch" else selection.replay
                        result = compare(_select(AssetView(other), args, other=True))
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (OSError, ValueError, TypeError, ImportError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
