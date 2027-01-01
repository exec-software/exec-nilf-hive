"""Recompute fixed-layout derived ranges from captured inputs with trusted host code."""

from bisect import bisect_right
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import sys

from .archive import DataArchive, _SEGMENT
from .data import _MAX, _index
from .provenance import _MAX_ASSETS, _MAX_EDGES, _MAX_RESULTS, _name, _require, Provenance
from .regression import MAX_REPORT_BYTES, _json
from .views import AssetView


def _validate(book, sources, targets):
    """Check the entire requested subgraph before calling a host transform."""
    _require(isinstance(book, Provenance), "expected a provenance capture")
    book._compile()
    _require(type(sources) is dict and sources, "expected named source replacements")
    _require(type(targets) in (list, tuple) and 0 < len(targets) <= _MAX_ASSETS,
             "expected derived targets")
    for name, replacement in sources.items():
        _require(book.view(name).size == book.view(replacement).size, "source size changed")
    selected = set()
    for name in targets:
        book.view(name)
        _require(name not in sources and name not in selected, "ambiguous source or target")
        selected.add(name)
    order = [name for name in book._order if name in selected]
    available = set(sources)
    budget = MAX_REPORT_BYTES
    for name in order:
        edges = book._ranges[name][1]
        _require(edges, "target has no derived ranges")
        for edge in edges:
            src = edge.get("source")
            _require(src is not None, "cannot copy recorded visits onto new data")
            _require(src["asset"] in available, "missing source or intermediate target")
            _require(max(src["length"], edge["length"]) <= _MAX, "range exceeds 8 MiB")
            budget -= src["length"] + edge["length"]
            _require(budget >= 0, "recomputation exceeds 64 MiB of dependencies")
        available.add(name)
    return order


def _different(left, right, offset, length):
    """Trust equal segment identities. Check the selected bytes of differing segments."""
    end = offset + length
    while offset < end:
        index = offset // _SEGMENT
        stop = min(end, (index + 1) * _SEGMENT)
        if left.archive._edges[index] != right.archive._edges[index]:
            width = stop - offset
            if left.read(offset, width) != right.read(offset, width):
                return True
        offset = stop
    return False


def _changes(book, sources, order):
    """Compare each distinct input range once. Propagate possible changes without running code."""
    comparisons, affected = {}, {}
    for name in order:
        starts, ends, dirty = [], [], []
        for edge in book._ranges[name][1]:
            src = edge["source"]
            old, offset, length = src["asset"], src["offset"], src["length"]
            if old in sources:
                key = (old, offset, length)
                if key not in comparisons:
                    a, b = book.view(old), book.view(sources[old])
                    comparisons[key] = _different(a, b, offset, length)
                changed = comparisons[key]
            else:
                first, last = affected[old]
                i = bisect_right(last, offset)
                changed = i < len(first) and first[i] < offset + length
            if changed:
                starts.append(edge["offset"])
                ends.append(edge["offset"] + edge["length"])
                dirty.append(edge)
        affected[name] = starts, ends
        yield name, dirty


def plan(book, *, sources, targets, limit=16):
    """Preview candidate output intervals assuming fixed dependencies. Never invoke transforms."""
    _index(limit, _MAX_RESULTS + 1, "detail limit")
    order = _validate(book, sources, targets)
    result = {}
    for name, dirty in _changes(book, sources, order):
        spans = [dict(offset=edge["offset"], length=edge["length"], source=dict(edge["source"]))
                 for edge in dirty[:limit]]
        limit -= len(spans)
        result[name] = dict(ranges=len(book._ranges[name][1]), candidates=len(dirty),
                            candidate_bytes=sum(edge["length"] for edge in dirty),
                            spans=spans, truncated=len(spans) < len(dirty))
    return dict(schema="hive.incremental-plan.v1", root_sha256=book.summary()["root_sha256"],
                sources=dict(sources), targets=result)


def _configuration(book, sources, targets):
    """Validate transforms and destinations for both one-shot and session updates."""
    _require(type(targets) is dict, "expected named transforms")
    order = _validate(book, sources, list(targets))
    names, transforms = sources.copy(), {}
    existing = set(book._assets)
    count = len(book._edges)
    for old in order:
        entry = targets[old]
        _require(type(entry) is tuple and len(entry) == 2 and callable(entry[1]),
                 "expected a new name and a callable")
        new = _name(entry[0])
        _require(new not in existing, "duplicate destination asset")
        count += len(book._ranges[old][1])
        _require(len(existing) < _MAX_ASSETS and count <= _MAX_EDGES, "capture capacity exceeded")
        existing.add(new)
        names[old], transforms[old] = entry
    return order, names, transforms


def _render(transform, data, length):
    result = transform(data)
    _require(type(result) is bytes and len(result) == length,
             "transform must return immutable bytes of the original length")
    return result


def _attach(child, name, view, edges, names):
    """Rebind every dependency even when the output bytes have stayed the same."""
    child.asset(name, view)
    for edge in edges:
        src = edge["source"]
        child.derive(name, edge["offset"], edge["length"], source=names[src["asset"]],
                     source_offset=src["offset"], source_length=src["length"])


@contextmanager
def recompute(book, *, sources, targets):
    """Yield a fork with new derived assets and an execution report. Save inside the context.

    Map each old input name to a recorded replacement in this book. Map each old
    target to (fresh name, callable). The callable must be the same deterministic
    bytes -> bytes transform used for the original ranges. Unmapped bytes are
    constants. Layout, dependency intervals and sizes must remain unchanged.
    """
    order, names, transforms = _configuration(book, sources, targets)
    sources = sources.copy()
    child = book.fork()
    stats = {}
    with ExitStack() as stack:
        folder = Path(stack.enter_context(TemporaryDirectory(prefix="hive-incremental-")))
        for i, (old, possible) in enumerate(_changes(book, sources, order)):
            view, new = book.view(old), names[old]
            edits = []
            calls = rendered = changed = 0
            for edge in possible:
                src = edge["source"]
                source, start, size = src["asset"], src["offset"], src["length"]
                data = child.view(names[source]).read(start, size)
                # A previous transform can emit identical bytes, or change only
                # the part of a range outside this outgoing dependency.
                if source not in sources and data == book.view(source).read(start, size):
                    continue
                at, length = edge["offset"], edge["length"]
                result = _render(transforms[old], data, length)
                calls += 1
                rendered += length
                previous = view.read(at, length)
                if result != previous:
                    changed += sum(x != y for x, y in zip(previous, result))
                    edits.append((at, result))

            segments = 0
            if edits:
                path = folder / str(i)
                receipt = view.archive.replace_many(path, edits)
                segments = receipt["changed_segments"]
                archive = stack.enter_context(DataArchive.open(path, expected=receipt["root_sha256"]))
                view = AssetView(archive)
            edges = book._ranges[old][1]
            _attach(child, new, view, edges, names)
            stats[old] = dict(asset=new, root_sha256=view.archive.root_sha256,
                              ranges=len(edges), recomputed=calls, reused=len(edges) - calls,
                              recomputed_bytes=rendered, changed_ranges=len(edits),
                              changed_bytes=changed, changed_segments=segments)
        child._compile()
        yield child, dict(schema="hive.incremental.v1", sources=sources, targets=stats)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview fixed-layout changes without executing host code.")
    parser.add_argument("capture", type=Path)
    parser.add_argument("--expect-root", required=True, help="trusted capture root SHA-256")
    parser.add_argument("--source", action="append", nargs=2, required=True, metavar=("OLD", "NEW"))
    parser.add_argument("--target", action="append", required=True, metavar="ASSET")
    parser.add_argument("--limit", type=int, default=16, help="total range details, from 0 to 4096")
    args = parser.parse_args(argv)
    try:
        sources = dict(args.source)
        _require(len(sources) == len(args.source), "duplicate source")
        with Provenance.open(args.capture, expected=args.expect_root) as book:
            print(_json(plan(book, sources=sources, targets=args.target, limit=args.limit)))
        return 0
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        print(_json(dict(error=str(exc))), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
