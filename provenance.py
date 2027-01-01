"""Reopen pinned asset ranges, observed visits and source snapshots without a VM."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import sys

from .archive import DataArchive, _SEGMENT, pack_chunks
from .data import _MAX, _index, _publish
from .regression import MAX_REPORT_BYTES, _json
from .views import AssetView, _layout, _select, _selectors
from .visits import VisitIndex

_SCHEMA = "hive.provenance.v1"
_HEADER = struct.Struct("<4sI")
_MAX_ASSETS = 64
_MAX_RUNS = 16
_MAX_EDGES = 65536
_MAX_PATH = 16
_MAX_RESULTS = 4096


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _name(value):
    _require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", value),
             "expected a simple name of 1..64 characters")
    return value


def _keys(entry, *keys):
    _require(type(entry) is dict and entry.keys() == set(keys), "invalid provenance entry")


def _positive(n, maximum, label):
    _require(type(n) is int and 1 <= n <= maximum, f"invalid {label}")
    return n


def _encode(value):
    return _json(value).encode("ascii")


def _decode(raw):
    try:
        value = json.loads(raw.decode("ascii"))
        _require(_encode(value) == raw, "noncanonical provenance data")
        return value
    except (RecursionError, OverflowError, UnicodeError) as exc:
        raise ValueError("invalid provenance data") from exc


def _observations(values):
    _require(type(values) is dict and 1 <= len(values) <= 128
             and all(isinstance(k, str) and 0 < len(k.encode()) <= 128 for k in values)
             and all(v is None or type(v) in (str, bool, int, float) for v in values.values())
             and len(_encode(values)) <= 4096, "expected bounded scalar observations")
    return dict(values)


class _Window:
    """A seekable, length-limited archive inside the verified outer byte stream."""

    def __init__(self, parent, start, size):
        parent.archive._range(start, size)
        self.parent, self.start, self.size, self.pos = parent, start, size, 0

    def seek(self, offset):
        _index(offset, self.size + 1, "inner archive offset")
        self.pos = offset

    def read(self, length):
        _index(length, self.size - self.pos + 1, "inner archive read")
        result = self.parent.read(self.start + self.pos, length)
        self.pos += length
        return result


class Provenance:
    """Build a sparse map of disjoint writes and dependencies, or open a pinned capture."""

    def __init__(self):
        self._assets = {}
        self._runs = {}
        self._edges = []
        self._ranges = None
        self._outer = None
        self._evidence_bytes = 0
        self._metadata_bytes = 0

    def _editable(self):
        _require(self._outer is None, "a reopened capture is read-only")
        self._ranges = None

    def fork(self):
        """Borrow this capture's assets and evidence for a new, independently pinned snapshot.

        Keep the parent and any newly added views open until save completes.
        The builder only appends edges and bindings. Existing entries are immutable.
        """
        other = Provenance()
        other._assets = self._assets.copy()
        other._runs = self._runs.copy()
        other._edges = self._edges.copy()
        other._evidence_bytes = self._evidence_bytes
        other._metadata_bytes = self._metadata_bytes
        return other

    def asset(self, name, view):
        """Borrow an open view through save(). Names are labels, never paths."""
        self._editable()
        _require(_name(name) not in self._assets and len(self._assets) < _MAX_ASSETS,
                 "duplicate asset or too many assets")
        _require(isinstance(view, AssetView), "expected an open AssetView")
        self._assets[name] = view

    def view(self, name):
        _require(_name(name) in self._assets, "unknown capture asset")
        return self._assets[name]

    def visits(self, name, reference, *, source):
        """Include a validated visit stream and the host's exact source snapshot."""
        self._editable()
        self._add_run(name, reference, source, _encode(reference))

    def _add_run(self, name, reference, source, encoded):
        _require(_name(name) not in self._runs and len(self._runs) < _MAX_RUNS,
                 "duplicate visit stream or too many streams")
        _require(type(source) is bytes and 0 < len(source) <= _MAX, "expected 1 byte to 8 MiB of source")
        total = self._evidence_bytes + len(source) + len(encoded)
        _require(total <= MAX_REPORT_BYTES, "visit and source data exceed 64 MiB")
        index = VisitIndex(reference)
        self._runs[name] = (index, sha256(source).hexdigest(), source, encoded)
        self._evidence_bytes = total

    def source(self, visits):
        """Return inert bytes. No source in a capture is loaded as a program."""
        _require(_name(visits) in self._runs, "unknown visit stream")
        return self._runs[visits][2]

    def _range(self, asset, offset, length):
        view = self.view(asset)
        _positive(length, view.size, "span length")
        view.archive._range(offset, length)
        return dict(asset=asset, offset=offset, length=length)

    def _add_edge(self, edge):
        self._append_checked(edge, len(_encode(edge)) + 1)

    def _append_checked(self, edge, cost):
        size = self._metadata_bytes + cost
        _require(len(self._edges) < _MAX_EDGES and size <= _MAX, "too many provenance edges")
        self._edges.append(edge)
        self._metadata_bytes = size

    def record(self, name, offset, length, *, visits, frame, hit, values, following=None):
        """Bind output bytes to exact inputs at one visit and optionally its next cursor."""
        self._editable()
        edge = self._range(name, offset, length)
        _require(_name(visits) in self._runs, "unknown visit stream")
        index = self._runs[visits][0]
        values = _observations(values)
        _require(index.matches(frame, hit, values), "visit values disagree with the recorded inputs")
        if following is not None:
            following = _observations(following)
            _require(index.matches(frame, hit + 1, following), "following visit values disagree")
        self._add_edge(dict(edge, visits=visits, frame=frame, hit=hit, values=values, following=following))

    def derive(self, name, offset, length, *, source, source_offset, source_length):
        """Map a final span to the entire contributing input span, e.g. a drawing record."""
        self._editable()
        self._add_edge(self._derived(name, source, offset, length, source_offset, source_length))

    def _derived(self, name, source, offset, length, source_offset, source_length):
        edge = self._range(name, offset, length)
        parent = self._range(source, source_offset, source_length)
        return dict(edge, source=parent)

    def _derive_map(self, name, source, spans, previous):
        """Reuse checked, immutable edges only under identical asset names and bounds."""
        self._editable()
        layout = name, self.view(name).size, source, self.view(source).size
        cache = previous[1] if previous and previous[0] == layout else {}
        current = {}
        for row in spans:
            checked = cache.get(row)
            if checked is None:
                edge = self._derived(name, source, *row)
                checked = edge, len(_encode(edge)) + 1
            self._append_checked(*checked)
            current[row] = checked
        return layout, current

    def _compile(self):
        if self._ranges is not None:
            return
        _require(self._edges and self._runs, "expected a recorded visit and a range mapping")
        self._edges.sort(key=lambda edge: (edge["asset"], edge["offset"]))
        ranges = {name: ([], []) for name in self._assets}
        dependencies = {name: set() for name in self._assets}
        for edge in self._edges:
            starts, rows = ranges[edge["asset"]]
            _require(not rows or starts[-1] + rows[-1]["length"] <= edge["offset"],
                     "overlapping writes require an explicit last-writer choice")
            starts.append(edge["offset"])
            rows.append(edge)
            if "source" in edge:
                dependencies[edge["asset"]].add(edge["source"]["asset"])
        # Bound path depth independently of the order in which assets were declared.
        done, order = set(), []
        for _ in range(_MAX_PATH):
            ready = sorted(name for name, parents in dependencies.items() if name not in done and parents <= done)
            if not ready:
                break
            order.extend(ready)
            done.update(ready)
        _require(len(done) == len(dependencies), "cyclic or excessively deep provenance")
        self._ranges, self._order = ranges, order

    def _manifest(self):
        assets = [dict(name=name, root=v.archive.root_sha256, size=v.archive.summary()["wire_bytes"])
                  for name, v in sorted(self._assets.items())]
        runs = [dict(name=name, digest=digest, source=len(source), report=len(report))
                for name, (_, digest, source, report) in sorted(self._runs.items())]
        return dict(schema=_SCHEMA, assets=assets, runs=runs, edges=self._edges)

    def save(self, output):
        """Atomically publish one HVA1 file. No path or ambient project state is captured."""
        self._compile()
        manifest = self._manifest()
        index = _encode(manifest)
        _positive(len(index), _MAX, "provenance index size")
        total = _HEADER.size + len(index) + self._evidence_bytes + sum(a["size"] for a in manifest["assets"])

        def parts():
            yield _HEADER.pack(b"HVP1", len(index))
            yield index
            for run in manifest["runs"]:
                _, _, source, report = self._runs[run["name"]]
                yield source
                yield report
            for asset in manifest["assets"]:
                yield from self.view(asset["name"]).archive.wire_chunks()

        receipt = pack_chunks(parts(), output, size=total)
        return dict(receipt, assets=len(self._assets), streams=len(self._runs), edges=len(self._edges))

    @classmethod
    @contextmanager
    def open(cls, path, *, expected):
        """Validate the capture index and all bindings. Read asset payloads on demand."""
        _require(isinstance(expected, str), "expected a trusted capture root")
        with DataArchive.open(path, expected=expected) as outer:
            book = cls()
            try:
                book._load(outer)
            except (KeyError, TypeError, IndexError, RecursionError, OverflowError) as exc:
                raise ValueError("invalid provenance capture") from exc
            book._outer = outer
            yield book

    def _load(self, outer):
        reader = AssetView(outer)
        magic, size = _HEADER.unpack(reader.read(0, _HEADER.size))
        _require(magic == b"HVP1", "expected a provenance capture")
        _positive(size, _MAX, "index size")
        manifest = _decode(reader.read(_HEADER.size, size))
        _keys(manifest, "schema", "assets", "runs", "edges")
        _require(manifest["schema"] == _SCHEMA, "unknown provenance schema")
        for field, maximum in (("assets", _MAX_ASSETS), ("runs", _MAX_RUNS), ("edges", _MAX_EDGES)):
            _require(type(manifest[field]) is list and 1 <= len(manifest[field]) <= maximum,
                     f"invalid {field} list")
        cursor = _HEADER.size + size
        for run in manifest["runs"]:
            _keys(run, "name", "source", "report", "digest")
            length = _positive(run["source"], _MAX, "source size")
            count = _positive(run["report"], MAX_REPORT_BYTES, "visit report size")
            _require(self._evidence_bytes + length + count <= MAX_REPORT_BYTES, "oversized evidence")
            source = reader.read(cursor, length)
            _require(sha256(source).hexdigest() == run["digest"], "source snapshot mismatch")
            cursor += length
            end = outer._range(cursor, count)
            raw = b"".join(outer._chunks(cursor, end, segment=reader._segment))
            self._add_run(run["name"], _decode(raw), source, raw)
            cursor = end
        for item in manifest["assets"]:
            _keys(item, "name", "root", "size")
            _require(type(item["root"]) is str, "missing asset root")
            length = _positive(item["size"], outer.size, "asset size")
            window = _Window(reader, cursor, length)
            self.asset(item["name"], AssetView(DataArchive(window, length, item["root"])))
            cursor += length
        _require(cursor == outer.size, "unexpected trailing capture bytes")
        for edge in manifest["edges"]:
            if "source" in edge:
                _keys(edge, "asset", "offset", "length", "source")
                src = edge["source"]
                _keys(src, "asset", "offset", "length")
                self.derive(edge["asset"], edge["offset"], edge["length"], source=src["asset"],
                            source_offset=src["offset"], source_length=src["length"])
            else:
                _keys(edge, "asset", "offset", "length", "visits", "frame", "hit", "values", "following")
                self.record(edge["asset"], edge["offset"], edge["length"], visits=edge["visits"],
                            frame=edge["frame"], hit=edge["hit"], values=edge["values"],
                            following=edge["following"])
        self._compile()
        _require(self._manifest() == manifest, "noncanonical capture order")

    def summary(self):
        self._compile()
        manifest = self._manifest()
        return dict(schema=_SCHEMA, root_sha256=self._outer.root_sha256 if self._outer else None,
                    assets=manifest["assets"], runs=manifest["runs"], edges=len(self._edges))

    def verify(self):
        """Verify all inner payloads, including ranges with no recorded writer."""
        info = self.summary()
        info["content_sha256"] = {name: view.archive.verify() for name, view in self._assets.items()}
        return info

    def _writer(self, edge):
        index, digest, _, _ = self._runs[edge["visits"]]
        site = index.site(edge["frame"], edge["hit"])
        return dict(site, visits=edge["visits"], source_sha256=digest,
                    values=dict(edge["values"]), following=dict(edge["following"]) if edge["following"] else None)

    def _intersections(self, asset, offset, length):
        """Partition the exact query into covered spans and explicit holes."""
        starts, edges = self._ranges[asset]
        pos = max(0, bisect_right(starts, offset) - 1)
        stop = offset + length
        while pos < len(edges) and starts[pos] < stop:
            edge = edges[pos]
            end = min(stop, edge["offset"] + edge["length"])
            if offset < starts[pos]:
                yield offset, starts[pos] - offset, None
                offset = starts[pos]
            if offset < end:
                yield offset, end - offset, edge
                offset = end
            pos += 1
        if offset < stop:
            yield offset, stop - offset, None

    def _check_bytes(self, asset, start, count):
        # Check the actual data selected as well as both enclosing indexes.
        for i in range(start // _SEGMENT, (start + count - 1) // _SEGMENT + 1):
            self.view(asset)._segment(i)

    def _coordinates(self, coordinates):
        """Validate explicit interpretations even when a visit emitted nothing."""
        if coordinates is None:
            return {}
        _require(type(coordinates) is dict, "expected asset coordinate formats")
        result = {}
        for name, spec in coordinates.items():
            self.view(name)
            _require(type(spec) is str, "expected a coordinate kind or packed layout")
            if spec in ("pixel", "plane", "text", "sample"):
                result[name] = dict(kind=spec)
            else:
                _layout(spec)
                result[name] = dict(kind="field", layout=spec)
        return result

    def _effects(self, writers, coordinates):
        """Walk the dependency order once for the union of all contributing visits."""
        formats = self._coordinates(coordinates)
        if not writers:
            return []

        def endpoint(view, at, spec):
            cell = view.at(at, **spec)
            if cell is None:
                return None
            # A write may touch just one byte of a larger scalar.
            return dict(selector=cell.selector, offset=cell.offset, length=cell.codec.width,
                        within=at - cell.offset)

        affected, spans = {}, []
        budget = MAX_REPORT_BYTES
        for asset in self._order:
            starts, ends = [], []
            for edge in self._ranges[asset][1]:
                if "source" in edge:
                    src = edge["source"]
                    first, last = affected[src["asset"]]
                    # First affected interval ending strictly beyond the source start.
                    i = bisect_right(last, src["offset"])
                    if i == len(first) or first[i] >= src["offset"] + src["length"]:
                        continue
                    kind = "derived"
                else:
                    if (edge["visits"], edge["frame"], edge["hit"]) not in writers:
                        continue
                    kind = "direct"
                start, count = edge["offset"], edge["length"]
                budget -= count
                _require(budget >= 0 and len(spans) < _MAX_RESULTS, "too many recorded effects")
                self._check_bytes(asset, start, count)
                span = dict(asset=asset, offset=start, length=count, kind=kind)
                if asset in formats:
                    view, spec = self.view(asset), formats[asset]
                    span["first"] = endpoint(view, start, spec)
                    span["last"] = endpoint(view, start + count - 1, spec)
                spans.append(span)
                starts.append(start)
                ends.append(start + count)
            affected[asset] = starts, ends
        return spans

    def outputs(self, visits, frame, hit, *, coordinates=None):
        """Find the recorded direct and derived effects of a single observed visit."""
        self._compile()
        _require(_name(visits) in self._runs, "unknown visit stream")
        index, digest, _, _ = self._runs[visits]
        site = index.site(frame, hit)
        spans = self._effects({(visits, frame, hit)}, coordinates)
        return dict(schema="hive.provenance-outputs.v1", status="recorded" if spans else "unknown",
                    root_sha256=self._outer.root_sha256 if self._outer else None, spans=spans,
                    visit=dict(site, visits=visits, source_sha256=digest))

    def explain(self, name, offset, length=1):
        """Trace a byte range through every contributing span. Never infer ownership of gaps."""
        self._compile()
        query = self._range(name, offset, length)
        spans = []
        budget = MAX_REPORT_BYTES

        def follow(region, path):
            nonlocal budget
            asset, start, count = region["asset"], region["offset"], region["length"]
            budget -= count
            _require(budget >= 0, "trace exceeds 64 MiB of logical ranges")
            self._check_bytes(asset, start, count)
            for at, width, edge in self._intersections(asset, start, count):
                route = path + [dict(asset=asset, offset=at, length=width)]
                if edge and "source" in edge:
                    follow(edge["source"], route)
                else:
                    _require(len(spans) < _MAX_RESULTS, "trace exceeds 4096 results")
                    spans.append(dict(path=route, writer=self._writer(edge) if edge else None))

        follow(query, [])
        covered = sum(item["writer"] is not None for item in spans)
        status = "complete" if covered == len(spans) else "partial" if covered else "unknown"
        return dict(schema="hive.provenance-trace.v1", status=status, query=query, spans=spans,
                    root_sha256=self._outer.root_sha256 if self._outer else None,
                    asset_root=self.view(name).archive.root_sha256)

    def trace(self, name, selection):
        """Resolve a typed selection belonging to this exact asset and revision."""
        _require(selection.view is self.view(name), "selection belongs to a different asset")
        return dict(self.explain(name, selection.offset, selection.codec.width), selection=selection.describe())

    def related(self, name, selection, *, coordinates=None):
        """Trace a selection and list the union of its known writers' recorded effects."""
        trace = self.trace(name, selection)
        writers = {(w["visits"], w["frame"], w["hit"]) for item in trace["spans"]
                   if (w := item["writer"]) is not None}
        return dict(schema="hive.provenance-related.v1", trace=trace,
                    effects=self._effects(writers, coordinates))


def _formats(args):
    formats = {}
    for name, spec in args.formats:
        _require(name not in formats, "duplicate asset coordinate format")
        formats[name] = spec
    return formats


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("inspect", "verify", "trace", "outputs", "source", "export", "related"):
        cmd = commands.add_parser(action)
        cmd.add_argument("capture", type=Path)
        cmd.add_argument("--expect-root", required=True, help="trusted capture root SHA-256")
        if action in ("trace", "export", "related"):
            cmd.add_argument("--asset", required=True)
        if action in ("outputs", "related"):
            cmd.add_argument("--as", dest="formats", action="append", nargs=2, default=[],
                             metavar=("ASSET", "FORMAT"), help="text, sample, pixel, plane or packed layout")
        if action == "related":
            _selectors(cmd)
        if action == "trace":
            _selectors(cmd).add_argument("--offset", type=int)
            cmd.add_argument("--length", type=int, help="number of bytes with --offset")
        if action in ("source", "outputs"):
            cmd.add_argument("--visits", required=True)
        if action == "outputs":
            cmd.add_argument("--frame", type=int, required=True)
            cmd.add_argument("--hit", type=int, required=True)
        if action in ("source", "export"):
            cmd.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        with Provenance.open(args.capture, expected=args.expect_root) as book:
            if args.action == "inspect":
                result = book.summary()
            elif args.action == "verify":
                result = book.verify()
            elif args.action == "outputs":
                result = book.outputs(args.visits, args.frame, args.hit, coordinates=_formats(args))
            elif args.action == "related":
                selection = _select(book.view(args.asset), args)
                result = book.related(args.asset, selection, coordinates=_formats(args))
            elif args.action == "source":
                data = book.source(args.visits)
                result = dict(saved=str(_publish(args.output, data)), source_sha256=sha256(data).hexdigest())
            elif args.action == "export":
                result = book.view(args.asset).archive.export(args.output)
            elif args.offset is not None:
                _require(args.count is None and args.layout is None and not args.start,
                         "unexpected selector options for a byte range")
                result = book.explain(args.asset, args.offset, 1 if args.length is None else args.length)
            else:
                _require(args.length is None, "--length requires --offset")
                result = book.trace(args.asset, _select(book.view(args.asset), args))
        print(_json(result))
        return 0
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        print(_json({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
