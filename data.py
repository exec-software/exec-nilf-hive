"""Read, edit and export inert HVD1 data graphs. All offsets are zero based."""

from __future__ import annotations

import argparse
from dataclasses import InitVar, dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile

_HEADER = struct.Struct("<4sIIII")
_KINDS = ("bytes", "utf8", "bgr24")
_PAGE = 4096
_MAX = 8 * 1024 * 1024
_DIM = 16384
_WIRE = _MAX + _HEADER.size + 4 * _DIM


def _layout(kind, width, height, size):
    if type(size) is not int or not 0 <= size <= _MAX:
        raise ValueError("expected at most 8 MiB of logical data")
    if type(width) is not int or type(height) is not int:
        raise TypeError("expected integer dimensions")
    if kind == "bgr24":
        if not (1 <= width <= _DIM and 1 <= height <= _DIM and size == 3 * width * height):
            raise ValueError("expected a complete BGR24 raster with dimensions in 1..16384")
        return width * 3, height
    if kind not in ("bytes", "utf8") or width or height:
        raise ValueError("expected bytes or utf8 without dimensions")
    return _PAGE, (size + _PAGE - 1) // _PAGE


def _read(path, maximum):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError("expected a bounded regular file")
        data = stream.read(maximum + 1)
        if len(data) != info.st_size:
            raise ValueError("file size changed while reading")
        return data


def _publish(path, data):
    path = Path(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        ready = Path(stage) / "ready"
        ready.write_bytes(data)
        os.link(ready, path)  # Atomic creation, including when two writers race.
    return path


def _index(value, stop, name):
    if type(value) is not int or not 0 <= value < stop:
        raise ValueError(f"{name} outside 0..{stop - 1}")


@dataclass(frozen=True)
class DataGraph:
    """An immutable snapshot. A span is a logical row or page, never a file offset."""

    _wire: bytes = field(repr=False)
    expected: InitVar[str | None] = None
    kind: str = field(init=False)
    width: int = field(init=False)
    height: int = field(init=False)
    size: int = field(init=False)
    sha256: str = field(init=False)
    _edges: tuple = field(init=False, repr=False)
    _stride: int = field(init=False, repr=False)
    _start: int = field(init=False, repr=False)

    def __post_init__(self, expected):
        wire = self._wire
        if type(wire) is not bytes or not _HEADER.size <= len(wire) <= _WIRE:
            raise ValueError("expected bounded immutable HVD1 bytes")
        digest = sha256(wire).hexdigest()
        if expected is not None and (type(expected) is not str or digest != expected):
            raise ValueError("data graph SHA-256 mismatch")
        magic, code, width, height, size = _HEADER.unpack_from(wire)
        if magic != b"HVD1" or not 1 <= code <= len(_KINDS):
            raise ValueError("unknown data graph version or kind")
        kind = _KINDS[code - 1]
        stride, count = _layout(kind, width, height, size)
        start = _HEADER.size + 4 * count
        if start > len(wire):
            raise ValueError("truncated span table")
        edges = struct.unpack_from(f"<{count}I", wire, _HEADER.size)
        physical = 0
        for i, slot in enumerate(edges):
            length = min(stride, size - i * stride)
            # Only the final text or byte page may have a short payload.
            if slot > physical or (slot < physical and length != stride):
                raise ValueError(f"invalid payload reference at span {i}")
            if slot == physical:
                physical += 1
        if len(wire) != start + physical * stride - (count * stride - size):
            raise ValueError("incorrect data graph payload size")
        for name, value in (("kind", kind), ("width", width), ("height", height),
                            ("size", size), ("_edges", edges), ("_stride", stride),
                            ("_start", start), ("sha256", digest)):
            object.__setattr__(self, name, value)
        if kind == "utf8":
            self.raw().decode("utf-8")  # A scalar may cross a page boundary.

    @classmethod
    def decode(cls, wire, *, expected=None):
        """Check a host-supplied SHA-256 over the same immutable bytes we consume."""
        return cls(wire, expected=expected)

    @classmethod
    def load(cls, path, *, expected=None):
        return cls.decode(_read(path, _WIRE), expected=expected)

    @classmethod
    def pack(cls, data, *, kind="bytes", width=0, height=0):
        if type(data) is not bytes:
            raise TypeError("expected immutable bytes")
        stride, count = _layout(kind, width, height, len(data))
        table = bytearray(_HEADER.pack(b"HVD1", _KINDS.index(kind) + 1, width, height, len(data)))
        slots = {}
        for i in range(count):
            chunk = data[i * stride:(i + 1) * stride]
            table.extend(struct.pack("<I", slots.setdefault(chunk, len(slots))))
        return cls(bytes(table) + b"".join(slots))

    @classmethod
    def bgr24(cls, width, height, pixels):
        return cls.pack(pixels, kind="bgr24", width=width, height=height)

    def __bytes__(self):
        return self._wire

    def save(self, path):
        """Publish one complete new file without replacing an existing name."""
        return _publish(path, self._wire)

    def summary(self):
        return {"schema": "hive.data.v1", "sha256": self.sha256, "kind": self.kind,
                "width": self.width, "height": self.height, "bytes": self.size,
                "wire_bytes": len(self._wire), "spans": len(self._edges),
                "payloads": len(set(self._edges))}

    def span(self, index):
        _index(index, len(self._edges), "span")
        offset = self._start + self._edges[index] * self._stride
        return self._wire[offset:offset + self._stride]

    def raw(self):
        return b"".join(self.span(i) for i in range(len(self._edges)))

    def inspect(self, index, *, limit=16):
        """Describe one edge and its payload's consumers without dumping the asset."""
        _index(limit, 1025, "limit")
        data = self.span(index)
        slot = self._edges[index]
        users = [i for i, ref in enumerate(self._edges) if ref == slot]
        return {"span": index, "payload": slot, "sha256": sha256(data).hexdigest(),
                "offset": self._stride * index, "wire_offset": self._start + slot * self._stride,
                "bytes": len(data), "users": users[:limit], "total": len(users),
                "truncated": len(users) > limit}

    def locate(self, offset, *, limit=16):
        """Follow a logical byte to its span, physical byte and other consumers."""
        _index(offset, self.size, "offset")
        index, within = divmod(offset, self._stride)
        info = self.inspect(index, limit=limit)
        info.update(within=within, wire_byte=info["wire_offset"] + within)
        return info

    def pixel(self, x, y):
        """Map a displayed pixel to logical bytes and the shared physical payload."""
        if self.kind != "bgr24":
            raise ValueError("expected a BGR24 graph")
        _index(x, self.width, "x")
        _index(y, self.height, "y")
        slot = self._edges[y]
        pos = self._start + slot * self._stride + x * 3
        return {"x": x, "y": y, "row": y, "span": y, "payload": slot,
                "offset": y * self._stride + x * 3, "wire_offset": pos,
                "rgb": self._wire[pos:pos + 3][::-1].hex()}

    def replace(self, index, data):
        """Copy on write. Other spans sharing the old payload retain their bytes."""
        original = self.span(index)
        if type(data) is not bytes or len(data) != len(original):
            raise ValueError("replacement must contain exactly one span of the same length")
        if data == original:
            return self
        raw = bytearray(self.raw())
        offset = index * self._stride
        raw[offset:offset + len(data)] = data
        return self.pack(bytes(raw), kind=self.kind, width=self.width, height=self.height)

    def diff(self, other, *, limit=16):
        _index(limit, 1025, "limit")
        if (self.kind, self.width, self.height) != (other.kind, other.width, other.height):
            raise ValueError("data graph layouts differ")
        changed = []
        total = 0
        for i in range(max(len(self._edges), len(other._edges))):
            if (i >= len(self._edges) or i >= len(other._edges) or self.span(i) != other.span(i)):
                if total < limit:
                    changed.append(i)
                total += 1
        return {"total": total, "changed": changed, "truncated": total > limit}

    def png(self):
        """Encode an opaque 8-bit RGB PNG, one unfiltered scanline at a time."""
        if self.kind != "bgr24":
            raise ValueError("PNG export requires a BGR24 graph")
        import zlib

        def chunk(tag, body):
            return (struct.pack(">I", len(body)) + tag + body
                    + struct.pack(">I", zlib.crc32(tag + body)))

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        compressor = zlib.compressobj()
        compressed = bytearray()
        row = bytearray(self._stride + 1)
        for i in range(self.height):
            bgr = self.span(i)
            row[1::3], row[2::3], row[3::3] = bgr[2::3], bgr[1::3], bgr[0::3]
            compressed.extend(compressor.compress(row))
        compressed.extend(compressor.flush())
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                + chunk(b"IDAT", bytes(compressed)) + chunk(b"IEND", b""))


def replay(first, second, x, y):
    """Run a pinned reader in one locked VM, including a stale pin and restore."""
    from . import Graph, LiveBuffer, link

    if first.sha256 == second.sha256:
        raise ValueError("replay needs two distinct revisions")
    a, b = first.pixel(x, y), second.pixel(x, y)
    g = Graph()
    path = g.call("nil::std::system::arg", 0)
    pin = g.call("nil::std::system::arg", 1)
    read = g.call("nil::std::io::read_regular_bytes", path, g(_WIRE).cast("i64"))
    value = g.choose(read.method("is_ok"),
                     lambda: g.call("nil::std::hive::hive_data_pixel", read.method("unwrap"), pin, x, y),
                     lambda: -1)
    g.print(value)
    g.ret(0)
    program = (link("nil.std.core") + link("nil.std.system.std_sys") + link("nil.std.io.file")
               + link("nil.std.hive.data") + bytes(g))
    files = {"probe.hvb": program, "a.hvd": bytes(first), "b.hvd": bytes(second)}
    runs = []
    with LiveBuffer("probe.hvb", files, integer_limits={}, stdout_limit=32,
                    args=["a.hvd", first.sha256]) as live:
        for name, graph, pin, pixel in (("a.hvd", first, first.sha256, a),
                                        ("b.hvd", second, first.sha256, None),
                                        ("b.hvd", second, second.sha256, b),
                                        ("a.hvd", first, first.sha256, a)):
            event = live.vm.rerun(args=[name, pin]) if runs else live.wait()
            expected = -1 if pixel is None else int(pixel["rgb"], 16)
            if (event["stdout"] != f"{expected}\n".encode() or event.get("exitCode") != 0
                    or (event["generation"], event["run"]) != (1, len(runs) + 1)
                    or (runs and event["pid"] != runs[0]["pid"])):
                raise RuntimeError("pinned guest probe disagreed with the host or changed generation")
            runs.append({"pid": event["pid"], "generation": event["generation"], "run": event["run"],
                         "graph": graph.sha256, "expected": pin, "accepted": pixel is not None,
                         "pixel": pixel})
    return {"probe": {"function": "main", "node": value.id, "sha256": sha256(program).hexdigest()},
            "runs": runs}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("pack", "inspect", "diff", "replace", "export", "replay"):
        cmd = commands.add_parser(name)
        cmd.add_argument("source", type=Path)
        if name == "pack":
            cmd.add_argument("--kind", choices=_KINDS, default="bytes")
            cmd.add_argument("--width", type=int, default=0)
            cmd.add_argument("--height", type=int, default=0)
        else:
            cmd.add_argument("--expect", required=name in ("replace", "replay"), help="trusted input SHA-256")
        if name in ("pack", "export", "replace"):
            cmd.add_argument("-o", "--output", required=True, type=Path, help="new file")
        if name in ("inspect", "diff"):
            cmd.add_argument("--limit", type=int, default=16)
        if name == "inspect":
            query = cmd.add_mutually_exclusive_group()
            query.add_argument("--span", type=int)
            query.add_argument("--offset", type=int, help="logical byte offset")
            query.add_argument("--pixel", type=int, nargs=2, metavar=("X", "Y"))
        if name in ("diff", "replay"):
            cmd.add_argument("other", type=Path)
            cmd.add_argument("--expect-other", required=name == "replay", help="trusted second SHA-256")
        if name == "replay":
            cmd.add_argument("--pixel", type=int, nargs=2, required=True, metavar=("X", "Y"))
        if name == "replace":
            cmd.add_argument("--span", type=int, required=True)
            cmd.add_argument("--from-file", type=Path, required=True)
        if name == "export":
            cmd.add_argument("--span", type=int, help="export one raw span")
            cmd.add_argument("--format", choices=("raw", "png", "txt"), required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "pack":
            graph = DataGraph.pack(_read(args.source, _MAX), kind=args.kind,
                                   width=args.width, height=args.height)
        else:
            graph = DataGraph.load(args.source, expected=args.expect)
        result = graph.summary()
        if args.action == "inspect":
            _index(args.limit, 1025, "limit")
            if args.offset is not None:
                result["node"] = graph.locate(args.offset, limit=args.limit)
            elif args.span is not None:
                result["node"] = graph.inspect(args.span, limit=args.limit)
            elif args.pixel is not None:
                result["pixel"] = graph.pixel(*args.pixel)
        elif args.action == "replay":
            other = DataGraph.load(args.other, expected=args.expect_other)
            result = replay(graph, other, *args.pixel)
        elif args.action == "diff":
            other = DataGraph.load(args.other, expected=args.expect_other)
            result.update(other=other.sha256, diff=graph.diff(other, limit=args.limit))
        elif args.action == "export":
            if args.format == "txt" and graph.kind != "utf8":
                raise ValueError("text export requires a utf8 graph")
            if args.span is not None:
                if args.format != "raw":
                    raise ValueError("span export requires raw format")
                raw = graph.span(args.span)
            else:
                raw = graph.png() if args.format == "png" else graph.raw()
            result["saved"] = str(_publish(args.output, raw))
        else:
            if args.action == "replace":
                replacement = _read(args.from_file, len(graph.span(args.span)))
                graph = graph.replace(args.span, replacement)
                result = dict(graph.summary(), previous=args.expect)
            result["saved"] = str(graph.save(args.output))
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (OSError, ValueError, TypeError, ImportError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
