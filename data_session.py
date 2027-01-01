"""Keep fixed-size data graphs live across edits. Publish only on explicit freeze."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass
from struct import Struct

from .data import _MAX, _index
from .incremental import _attach, _configuration, _different, _render
from .provenance import Provenance, _MAX_ASSETS, _MAX_EDGES, _name, _positive, _require
from .regression import MAX_REPORT_BYTES
from .views import AssetView


# Session slots are at most 64 MiB. Store history as compact, immutable
# coordinates, independent of the current source binding and HVP1 manifest.
_SPAN = Struct("<4I")


def _mapping(rows, output, source, limit):
    """Normalize a complete last-writer map. Uncovered bytes stay unattributed."""
    checked = []
    for row in rows:
        _require(len(checked) < limit, "too many projection ranges")
        _require(type(row) in (list, tuple) and len(row) == 4, "expected four projection coordinates")
        at, width, start, length = row
        output._range(at, _positive(width, _MAX, "output length"))
        source._range(start, _positive(length, _MAX, "source length"))
        checked.append((at, width, start, length))
    data = bytearray()
    end = 0
    for row in sorted(checked):
        _require(row[0] >= end, "overlapping projection ranges")
        data.extend(_SPAN.pack(*row))
        end = row[0] + row[1]
    return bytes(data)


@dataclass(frozen=True)
class _State:
    bindings: dict
    archives: dict
    mappings: dict


class _Dependencies:
    """Index possibly overlapping input intervals by start and running maximum end."""

    def __init__(self, entries):
        self.entries = sorted(entries, key=lambda row: row[0])
        self.starts, self.ends = [], []
        end = 0
        for start, stop, _, _ in self.entries:
            end = max(end, stop)
            self.starts.append(start)
            self.ends.append(end)

    def affected(self, old, new, spans, pending):
        # Both the batch and derived writes are disjoint. Scan overlapping
        # windows once even when a single input feeds several edited ranges.
        done = 0
        changes = {}
        for lo, hi in spans:
            first = max(done, bisect_right(self.ends, lo))
            done = bisect_left(self.starts, hi)
            for i in range(first, done):
                start, stop, target, edge = self.entries[i]
                if stop <= lo:
                    continue
                key = start, stop
                if key not in changes:
                    changes[key] = _different(old, new, start, stop - start)
                if changes[key]:
                    pending[target].append(edge)


class DataSession:
    """Single-owner, revision-checked editing of a borrowed provenance graph.

    Map each source slot to a reserved scratch name and each target slot
    to (fresh name, deterministic bytes transform). Keep the original
    capture and its views open until the session closes. Slots are always
    addressed by their original names. No archive code is executed.

    For a moving output, map its template slot in projections to
    (fresh name, source slot, project). The host callback receives
    (previous output, previous source, next source) as views and returns
    (disjoint byte edits, complete last-writer map).
    Map entries are (output offset, length, source offset, length).
    The initial call must preserve the template's bytes.
    """

    def __init__(self, book, *, sources, targets, projections=None, history=8):
        _require(isinstance(book, Provenance), "expected a provenance capture")
        _require(type(sources) is dict and sources, "expected named source slots")
        _index(history, 33, "history")
        self._base = book.fork()
        initial = {name: name for name in sources}
        projections = {} if projections is None else projections
        _require(type(projections) is dict, "expected named projections")
        if projections and type(targets) is dict and not targets:
            self._base._compile()
            self._order, names, self._transforms = [], initial.copy(), {}
        else:
            self._order, names, self._transforms = _configuration(self._base, initial, targets)
        self._scratch = sources.copy()
        self._outputs = {k: names[k] for k in self._order}
        reserved = set(self._base._assets) | set(self._outputs.values())
        self._projections = {}
        for slot, entry in projections.items():
            _require(_name(slot) not in names, "ambiguous projection slot")
            _require(type(entry) is tuple and len(entry) == 3 and callable(entry[2]),
                     "expected a new name, a source slot and a projection")
            name, source, project = entry
            _require(_name(name) not in reserved, "duplicate destination asset")
            _require(_name(source) in sources, "expected a projection source slot")
            reserved.add(name)
            self._projections[slot] = (source, project)
            names[slot] = self._outputs[slot] = name
        for name in sources.values():
            _require(_name(name) not in reserved, "duplicate scratch name")
            reserved.add(name)
        _require(len(reserved) <= _MAX_ASSETS, "capture capacity exceeded")
        archives = {k: self._base.view(k).archive for k in names}
        total = sum(a.size for a in archives.values())
        _require(total <= MAX_REPORT_BYTES, "session slots exceed 64 MiB")
        # Charge whole logical slots, even though unchanged leaves are shared.
        self.history_limit = min(history, 2 * MAX_REPORT_BYTES // max(total, 1) - 1)
        self._undo = deque(maxlen=self.history_limit)
        self._redo = deque(maxlen=self.history_limit)
        entries = defaultdict(list)
        for target in self._order:
            for edge in self._base._ranges[target][1]:
                src = edge["source"]
                start = src["offset"]
                entries[src["asset"]].append((start, start + src["length"], target, edge))
        self._links = {k: _Dependencies(rows) for k, rows in entries.items()}
        self._busy = False
        self._revision = 0
        self._state = None
        self._checked = {}
        mappings = self._project(archives, {})
        self._activate(_State(initial, archives, mappings))

    def __enter__(self):
        self._check()
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        _require(not self._busy, "session update in progress")
        self._undo.clear()
        self._redo.clear()
        self._transforms.clear()
        self._projections.clear()
        self._checked.clear()
        self._links.clear()
        self._views.clear()
        self._state = self._base = self._book = self._template = None

    def _check(self):
        _require(self._state is not None, "closed data session")

    @property
    def revision(self):
        self._check()
        return self._revision

    @contextmanager
    def _guard(self, expected):
        self._check()
        _require(not self._busy, "session update in progress")
        _require(type(expected) is int and expected == self._revision, "stale session revision")
        self._busy = True
        try:
            yield
        finally:
            self._busy = False

    def _project(self, archives, stats):
        """Stage terminal projections alongside fixed targets, before committing either."""
        mappings = {}
        remaining = _MAX_EDGES - len(self._base._edges) - sum(
            len(self._base._ranges[slot][1]) for slot in self._order)
        for slot, (source, project) in self._projections.items():
            output, current = archives[slot], archives[source]
            initial = self._state is None
            previous = current if initial else self._state.archives[source]
            run = initial or previous.root_sha256 != current.root_sha256
            rendered = changed = changed_ranges = patches = 0
            if run:
                view = self._base.view(slot) if initial else self.view(slot)
                old = self._base.view(source) if initial else self.view(source)
                edits, rows = project(view, old, old if initial else AssetView(current))
                ordered = output._ordered_edits(edits)
                mapping = _mapping(rows, output, current, remaining)
                for at, end, data in ordered:
                    rendered += len(data)
                    before = view.read(at, end - at)
                    if before != data:
                        changed += sum(a != b for a, b in zip(before, data))
                        changed_ranges += 1
                _require(not initial or not changed, "initial projection changed template bytes")
                patches = len(ordered)
                if changed:
                    archives[slot] = output._overlay(ordered)
            else:
                mapping = self._state.mappings[slot]
            ranges = len(mapping) // _SPAN.size
            remaining -= ranges
            _require(remaining >= 0, "too many projection ranges")
            mappings[slot] = mapping
            stats[slot] = dict(asset=self._outputs[slot], root_sha256=archives[slot].root_sha256,
                               ranges=ranges, projected=run, patches=patches, recomputed_bytes=rendered,
                               changed_ranges=changed_ranges, changed_bytes=changed,
                               changed_segments=output.diff(archives[slot])["total"])
        return mappings

    def _activate(self, state):
        """Prepare a complete binding or visibility change before publishing any of it."""
        views = {name: AssetView(archive) for name, archive in state.archives.items()}
        names = {**state.bindings, **self._outputs}
        rebind = self._state is None or state.bindings != self._state.bindings
        if rebind:
            # Reuse fixed edges across moving footprints. Only baseline views
            # live in this template, so it cannot pin an old scratch revision.
            template = self._base.fork()
            for slot, name in state.bindings.items():
                if name == self._scratch[slot]:
                    template.asset(name, self._base.view(slot))
            for slot in self._order:
                _attach(template, names[slot], self._base.view(slot), self._base._ranges[slot][1], names)
        else:
            template = self._template
        if rebind or state.mappings != self._state.mappings:
            book = template.fork()
            checked = {}
            for slot, mapping in state.mappings.items():
                source, _ = self._projections[slot]
                book.asset(names[slot], views[slot])
                checked[slot] = book._derive_map(names[slot], names[source], _SPAN.iter_unpack(mapping),
                                                 self._checked.get(slot))
            book._compile()
            self._checked = checked
        else:
            book = self._book
        # All slots have fixed sizes. The checked index remains valid for
        # new contents, even when an output has no attributed ranges at all.
        book._assets.update({names[k]: v for k, v in views.items() if names[k] not in self._base._assets})
        self._book, self._state, self._views, self._template = book, state, views, template

    def view(self, slot):
        """Get a selection view scoped to the current revision."""
        self._check()
        _require(_name(slot) in self._views, "unknown session slot")
        return self._views[slot]

    def trace(self, slot, selection):
        """Follow a current selection. Never assign a VM writer to scratch bytes."""
        _require(selection.view is self.view(slot), "selection belongs to a different slot or revision")
        name = self._state.bindings.get(slot, self._outputs.get(slot))
        result = self._book.explain(name, selection.offset, selection.codec.width)
        return dict(result, selection=selection.describe(), revision=self._revision)

    def _schedule(self, name, archives, spans, pending):
        old = self.view(name)
        new = archives[name]
        if name in self._links and old.archive.root_sha256 != new.root_sha256:
            self._links[name].affected(old, AssetView(new), spans, pending)

    def _apply(self, bindings, archives, spans):
        pending, stats = defaultdict(list), {}
        for slot, intervals in spans.items():
            self._schedule(slot, archives, intervals, pending)
        for slot in self._order:
            view = self.view(slot)
            edits, touched = [], []
            changed = rendered = 0
            active = {}
            for edge in sorted(pending[slot], key=lambda e: e["offset"]):
                src = edge["source"]
                name = src["asset"]
                if name not in active:
                    active[name] = AssetView(archives[name])
                data = active[name].read(src["offset"], src["length"])
                at, size = edge["offset"], edge["length"]
                result = _render(self._transforms[slot], data, size)
                rendered += size
                old = view.read(at, size)
                if old != result:
                    changed += sum(a != b for a, b in zip(old, result))
                    edits.append((at, result))
                    touched.append((at, at + size))
            if edits:
                archives[slot] = view.archive.overlay(edits)
                self._schedule(slot, archives, touched, pending)
            count = len(self._base._ranges[slot][1])
            calls = len(pending[slot])
            stats[slot] = dict(asset=self._outputs[slot], root_sha256=archives[slot].root_sha256,
                               ranges=count, recomputed=calls, reused=count - calls,
                               recomputed_bytes=rendered, changed_ranges=len(edits), changed_bytes=changed,
                               changed_segments=view.archive.diff(archives[slot])["total"])
        mappings = self._project(archives, stats)
        previous = self._state
        self._activate(_State(bindings, archives, mappings))
        self._undo.append(previous)
        self._redo.clear()
        return self._advance(stats)

    def _advance(self, stats):
        self._revision += 1
        return dict(schema="hive.data-session.v1", revision=self._revision,
                    sources=self._state.bindings.copy(), targets=stats,
                    undo=len(self._undo), redo=len(self._redo))

    def bind(self, sources, *, expected_revision):
        """Atomically switch one or more slots to recorded assets of matching size."""
        with self._guard(expected_revision):
            _require(type(sources) is dict and sources, "expected source bindings")
            bindings = self._state.bindings.copy()
            archives = self._state.archives.copy()
            spans = {}
            for slot, name in sources.items():
                _require(slot in bindings, "unknown source slot")
                archive = self._base.view(name).archive
                _require(archive.size == archives[slot].size, "source size changed")
                bindings[slot], archives[slot] = name, archive
                spans[slot] = [(0, archive.size)]
            return self._apply(bindings, archives, spans)

    def patch(self, changes, *, expected_revision):
        """Apply batches of disjoint (offset, bytes) edits as a single scratch revision."""
        with self._guard(expected_revision):
            _require(type(changes) is dict and changes, "expected source edits")
            bindings = self._state.bindings.copy()
            archives = self._state.archives.copy()
            spans = {}
            for slot, edits in changes.items():
                _require(slot in bindings, "unknown source slot")
                archive = archives[slot]
                ordered = archive._ordered_edits(edits)
                _require(ordered, "empty edit batch")
                updated = archive._overlay(ordered)
                if updated is not archive:
                    bindings[slot], archives[slot] = self._scratch[slot], updated
                    spans[slot] = [(at, end) for at, end, _ in ordered]
            return self._apply(bindings, archives, spans)

    def _restore(self, source, destination, expected):
        with self._guard(expected):
            _require(source, "no saved revision in that direction")
            previous = self._state
            self._activate(source[-1])
            destination.append(previous)
            source.pop()
            return self._advance({})

    def undo(self, *, expected_revision):
        return self._restore(self._undo, self._redo, expected_revision)

    def redo(self, *, expected_revision):
        return self._restore(self._redo, self._undo, expected_revision)

    def freeze(self, output, *, expected_revision):
        """Publish a complete, independent capture without advancing the revision."""
        with self._guard(expected_revision):
            return dict(self._book.save(output), revision=self._revision)
