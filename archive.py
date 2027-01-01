"""Stream arbitrary binary files as an HVA1 index of checked HVD1 byte graphs."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import struct
import sys

from .data import DataGraph, _HEADER as _GRAPH_HEADER, _MAX, _PAGE, _index, _read, _regular, _stage

_SEGMENT = 1 << 20
_COUNT = 65536
_MAX_EDITS = 65536
_MAX_EDIT_BYTES = 64 << 20
_HEADER = struct.Struct("<4sQ")
_ENTRY = struct.Struct("<I32s")
_MAX_WIRE = _HEADER.size + _COUNT * (_ENTRY.size + _GRAPH_HEADER.size + _SEGMENT + 4 * (_SEGMENT // _PAGE))


def _count(size):
    if not 0 <= size <= _SEGMENT * _COUNT:
        raise ValueError("expected at most 64 GiB of logical data")
    return (size + _SEGMENT - 1) // _SEGMENT


def _exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("truncated archive or input")
    return data


def _summary(root, size, stored, payloads):
    return dict(schema="hive.archive.v1", root_sha256=root, bytes=size, wire_bytes=stored,
                segment_bytes=_SEGMENT, segments=_count(size), payloads=payloads)


def _write(path, size, graphs):
    """Reserve the table, stream distinct payloads, then commit the completed file."""
    table = bytearray(_HEADER.pack(b"HVA1", size))
    seen = set()
    content = sha256()
    start = _HEADER.size + _ENTRY.size * _count(size)
    with _stage(path) as out:
        out.seek(start)
        for graph in graphs:
            payload = bytes(graph)
            digest = bytes.fromhex(graph.sha256)
            table.extend(_ENTRY.pack(len(payload), digest))
            if digest not in seen:
                seen.add(digest)
                out.write(payload)
            content.update(graph.raw())
        if len(table) != start:
            raise ValueError("wrong segment count")
        stored = out.tell()
        out.seek(0)
        out.write(table)
    return dict(_summary(sha256(table).hexdigest(), size, stored, len(seen)),
                content_sha256=content.hexdigest(), saved=str(path))


def pack(source, output):
    """Pack one regular file. No extension, embedded path or codec is consulted."""
    with _regular(source, _SEGMENT * _COUNT) as (stream, size):
        def graphs():
            for offset in range(0, size, _SEGMENT):
                yield DataGraph.pack(_exact(stream, min(_SEGMENT, size - offset)))
            if stream.read(1):
                raise ValueError("input grew while packing")
        return _write(output, size, graphs())


def pack_chunks(chunks, output, *, size):
    """Pack a byte stream of known length without staging the unwrapped file."""
    if type(size) is not int:
        raise TypeError("expected an integer byte count")
    _count(size)

    def graphs():
        remaining = size
        buf = bytearray()
        for block in chunks:
            if type(block) is not bytes or len(block) > remaining:
                raise ValueError("expected immutable byte chunks within the declared length")
            remaining -= len(block)
            view = memoryview(block)
            while view:
                take = min(len(view), _SEGMENT - len(buf))
                buf.extend(view[:take])
                view = view[take:]
                if len(buf) == _SEGMENT:
                    yield DataGraph.pack(bytes(buf))
                    buf.clear()
        if remaining:
            raise ValueError("incomplete byte stream")
        if buf:
            yield DataGraph.pack(bytes(buf))

    return _write(output, size, graphs())


class DataArchive:
    """Use with DataArchive.open(path, expected=pin). Each access checks the leaf it reads."""

    @classmethod
    @contextmanager
    def open(cls, path, *, expected=None):
        with _regular(path, _MAX_WIRE) as (stream, stored):
            yield cls(stream, stored, expected)

    def __init__(self, stream, stored, expected):
        header = _exact(stream, _HEADER.size)
        magic, size = _HEADER.unpack(header)
        if magic != b"HVA1":
            raise ValueError("expected HVA1")
        table = _exact(stream, _ENTRY.size * _count(size))
        root = sha256(header + table).hexdigest()
        if expected is not None and (type(expected) is not str or root != expected):
            raise ValueError("archive root SHA-256 mismatch")
        # Offsets are derived from first appearances. The table has no paths or pointers.
        cursor = len(header) + len(table)
        locations = {}
        edges = []
        for i, (length, digest) in enumerate(_ENTRY.iter_unpack(table)):
            logical = min(_SEGMENT, size - i * _SEGMENT)
            pages = (logical + _PAGE - 1) // _PAGE
            overhead = _GRAPH_HEADER.size + 4 * pages
            if not overhead + min(logical, _PAGE) <= length <= overhead + logical:
                raise ValueError(f"invalid segment length at {i}")
            if digest not in locations:
                locations[digest] = (cursor, length, logical)
                cursor += length
            elif locations[digest][1:] != (length, logical):
                raise ValueError(f"inconsistent repeated segment at {i}")
            edges.append(digest)
        if cursor != stored:
            raise ValueError("incorrect archive length")
        self._stream, self._locations, self._edges = stream, locations, tuple(edges)
        self.size, self.root_sha256, self._stored = size, root, stored

    def summary(self):
        """Report the index. Use verify() when all referenced bytes must be checked."""
        return _summary(self.root_sha256, self.size, self._stored, len(self._locations))

    def segment(self, index):
        _index(index, len(self._edges), "segment")
        digest = self._edges[index]
        pos, length, logical = self._locations[digest]
        self._stream.seek(pos)
        graph = DataGraph.decode(_exact(self._stream, length), expected=digest.hex())
        if graph.kind != "bytes" or graph.size != logical:
            raise ValueError(f"invalid byte graph at segment {index}")
        return graph

    def wire_chunks(self):
        """Stream the pinned archive for embedding. Check each unique payload once."""
        yield _HEADER.pack(b"HVA1", self.size)
        yield b"".join(_ENTRY.pack(self._locations[digest][1], digest) for digest in self._edges)
        seen = set()
        for i, digest in enumerate(self._edges):
            if digest not in seen:
                seen.add(digest)
                yield bytes(self.segment(i))

    def locate(self, offset):
        """Follow a file offset through its segment to the shared physical page."""
        _index(offset, self.size, "offset")
        index, within = divmod(offset, _SEGMENT)
        return self._location(index, within, self.segment(index))

    def _location(self, index, within, graph):
        """Map a previously checked segment without re-reading its physical bytes."""
        offset = index * _SEGMENT + within
        page = graph.locate(within)
        pos = self._locations[self._edges[index]][0]
        return dict(offset=offset, segment=index, within=within, sha256=graph.sha256,
                    wire_byte=pos + page["wire_byte"], page=page)

    def _range(self, offset, length):
        _index(offset, self.size + 1, "offset")
        if length is None:
            length = self.size - offset
        _index(length, self.size - offset + 1, "length")
        return offset + length

    def _chunks(self, offset, end, *, segment=None):
        load = self.segment if segment is None else segment
        while offset < end:
            index, within = divmod(offset, _SEGMENT)
            graph = load(index)
            take = min(end - offset, graph.size - within)
            yield graph.read(within, take)
            offset += take

    def read(self, offset, length):
        """Read at most 8 MiB. Larger ranges can be streamed with export()."""
        _index(length, _MAX + 1, "length")
        return b"".join(self._chunks(offset, self._range(offset, length)))

    def verify(self):
        """Check every referenced graph and return the logical file SHA-256."""
        digest = sha256()
        for chunk in self._chunks(0, self.size):
            digest.update(chunk)
        return digest.hexdigest()

    def export(self, output, *, offset=0, length=None):
        end = self._range(offset, length)
        digest = sha256()
        with _stage(output) as out:
            for chunk in self._chunks(offset, end):
                digest.update(chunk)
                out.write(chunk)
        return dict(self.summary(), saved=str(output), offset=offset, written=end - offset,
                    output_sha256=digest.hexdigest())

    def replace(self, output, offset, data):
        """Write a new archive with one fixed-size edit."""
        receipt = self.replace_many(output, [(offset, data)])
        del receipt["edits"], receipt["changed_segments"]
        return receipt

    def _ordered_edits(self, edits):
        ordered = []
        total = 0
        for offset, data in edits:
            if type(data) is not bytes or not 0 < len(data) <= _MAX:
                raise ValueError("expected 1 byte through 8 MiB of replacement data")
            total += len(data)
            if len(ordered) >= _MAX_EDITS or total > _MAX_EDIT_BYTES:
                raise ValueError("expected at most 65536 edits and 64 MiB of replacement data")
            ordered.append((offset, self._range(offset, len(data)), data))
        ordered.sort(key=lambda edit: edit[0])
        previous = 0
        for start, end, _ in ordered:
            if start < previous:
                raise ValueError("overlapping archive edits")
            previous = end
        return ordered

    def _edited_segments(self, ordered, *, sparse):
        """Apply a batch in logical order. Only publication needs the untouched leaves."""
        pos = 0
        for i in range(len(self._edges)):
            base = i * _SEGMENT
            stop = min(self.size, base + _SEGMENT)
            if sparse and pos == len(ordered):
                break
            if pos == len(ordered) or ordered[pos][0] >= stop:
                if not sparse:
                    yield i, self.segment(i), False
                continue
            graph = self.segment(i)
            original = graph.raw()
            buf = bytearray(original)
            while pos < len(ordered) and ordered[pos][0] < stop:
                start, end, data = ordered[pos]
                lo, hi = max(start, base), min(end, stop)
                buf[lo - base:hi - base] = data[lo - start:hi - start]
                if end > stop:
                    break  # Resume the same edit in the next logical segment.
                pos += 1
            if buf != original:
                yield i, DataGraph.pack(bytes(buf)), True
            elif not sparse:
                yield i, graph, False

    def overlay(self, edits):
        """Borrow this archive and replace fixed byte ranges in memory.

        Keep the original open. Only touched leaves are read here. Use verify()
        to check all referenced data. No-op batches return the current snapshot.
        """
        if self.size > _MAX_EDIT_BYTES:
            raise ValueError("in-memory overlays require an archive of at most 64 MiB")
        return self._overlay(self._ordered_edits(edits))

    def _overlay(self, ordered):
        """Apply a validated batch to a size-bounded archive."""
        changes = {i: g for i, g, _ in self._edited_segments(ordered, sparse=True)}
        if not changes:
            return self
        # Keep only the current leaves and the original archive, never the edit history.
        source = self
        if isinstance(self, _Overlay):
            source = self._source
            changes = {**self._changes, **changes}
        changes = {i: g for i, g in changes.items() if bytes.fromhex(g.sha256) != source._edges[i]}
        return _Overlay(source, changes) if changes else source

    def replace_many(self, output, edits):
        """Apply disjoint (offset, bytes) edits in any order. An empty batch copies the archive.

        At most 65,536 edits, each 1 byte through 8 MiB and at most 64 MiB in total.
        Check all original segments and repack each changed logical segment once.
        """
        ordered = self._ordered_edits(edits)
        changed = 0

        def graphs():
            nonlocal changed
            for _, graph, modified in self._edited_segments(ordered, sparse=False):
                changed += modified
                yield graph

        receipt = _write(output, self.size, graphs())
        return dict(receipt, previous_root=self.root_sha256, edits=len(ordered), changed_segments=changed)

    def splice(self, output, offset, length, data):
        """Replace a bounded span and stream a canonical archive, even if its size changes."""
        if type(data) is not bytes or len(data) > _MAX:
            raise ValueError("expected at most 8 MiB of replacement bytes")
        _index(length, _MAX + 1, "length")
        end = self._range(offset, length)
        if length == len(data) and length:
            return self.replace(output, offset, data)

        def chunks():
            for i in range(len(self._edges)):
                graph = self.segment(i)  # Check even a leaf that is completely removed.
                base = i * _SEGMENT
                if offset > base:
                    yield graph.read(0, min(offset - base, graph.size))
                if base <= offset < base + graph.size:
                    yield data
                if end < base + graph.size:
                    start = max(0, end - base)
                    yield graph.read(start, graph.size - start)
            if offset == self.size:
                yield data

        receipt = pack_chunks(chunks(), output, size=self.size - length + len(data))
        return dict(receipt, previous_root=self.root_sha256)

    def replay(self, other, offset):
        """Probe one byte in a changed segment and restore it in the same VM."""
        from .data import replay_byte

        _index(offset, min(self.size, other.size), "offset")
        index, within = divmod(offset, _SEGMENT)
        before, after = self.segment(index), other.segment(index)
        if before.sha256 == after.sha256:
            raise ValueError("select an offset in a changed segment")
        return dict(replay_byte(before, after, within), offset=offset, segment=index,
                    within=within, root_sha256=self.root_sha256, other_root=other.root_sha256)

    def diff(self, other, *, limit=16):
        """Compare segment identities in the two indexes without reading payloads."""
        _index(limit, 1025, "limit")
        a, b = self._edges, other._edges
        changed = [i for i in range(max(len(a), len(b)))
                   if i >= len(a) or i >= len(b) or a[i] != b[i]]
        return dict(changed=changed[:limit], total=len(changed), truncated=len(changed) > limit)


class _Overlay(DataArchive):
    """A canonical in-memory HVA1 index with sparse immutable graph replacements."""

    def __init__(self, source, changes):
        self._source = source
        self._changes = {}
        shared, sizes = {}, {}
        table = bytearray(_HEADER.pack(b"HVA1", source.size))
        for i, digest in enumerate(source._edges):
            if i in changes:
                graph = changes[i]
                digest = bytes.fromhex(graph.sha256)
                self._changes[i] = shared.setdefault(digest, graph)
                length = len(bytes(graph))
            else:
                length = source._locations[digest][1]
            table.extend(_ENTRY.pack(length, digest))
            sizes[digest] = length
        # Reuse the reader's offset, length and identity checks on the index alone.
        super().__init__(BytesIO(table), len(table) + sum(sizes.values()), None)

    def segment(self, index):
        _index(index, len(self._edges), "segment")
        if index in self._changes:
            return self._changes[index]
        return self._source.segment(index)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("pack", "inspect", "verify", "export", "replace", "diff", "replay"):
        cmd = commands.add_parser(name)
        cmd.add_argument("source", type=Path)
        if name != "pack":
            cmd.add_argument("--expect-root", required=name in ("replace", "export", "replay"),
                             help="trusted SHA-256 of the header and segment table")
        if name in ("pack", "export", "replace"):
            cmd.add_argument("-o", "--output", type=Path, required=True, help="new file")
        if name in ("inspect", "export", "replace", "replay"):
            cmd.add_argument("--offset", type=int, required=name in ("replace", "replay"),
                             default=0 if name == "export" else None)
        if name == "export":
            cmd.add_argument("--length", type=int, help="bytes to write, default to end of file")
        if name == "replace":
            cmd.add_argument("--from-file", type=Path, required=True)
        if name in ("diff", "replay"):
            cmd.add_argument("other", type=Path)
            cmd.add_argument("--expect-other", required=name == "replay")
        if name == "diff":
            cmd.add_argument("--limit", type=int, default=16)
    args = parser.parse_args(argv)
    try:
        if args.action == "pack":
            result = pack(args.source, args.output)
        else:
            with DataArchive.open(args.source, expected=args.expect_root) as archive:
                result = archive.summary()
                if args.action == "verify":
                    result["content_sha256"] = archive.verify()
                elif args.action == "inspect" and args.offset is not None:
                    result["node"] = archive.locate(args.offset)
                elif args.action == "export":
                    result = archive.export(args.output, offset=args.offset, length=args.length)
                elif args.action == "replace":
                    result = archive.replace(args.output, args.offset, _read(args.from_file, _MAX))
                elif args.action in ("diff", "replay"):
                    with DataArchive.open(args.other, expected=args.expect_other) as other:
                        if args.action == "replay":
                            result = archive.replay(other, args.offset)
                        else:
                            result.update(other_root=other.root_sha256, diff=archive.diff(other, limit=args.limit))
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (OSError, ValueError, TypeError, ImportError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
