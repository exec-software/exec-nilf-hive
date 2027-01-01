"""Fingerprint and index complete visit streams. Replay retains only differences by default."""
from __future__ import annotations

import base64
from dataclasses import InitVar, dataclass, field
import hashlib
import re
from types import MappingProxyType

from . import _rerun, arithmetic, returns
from .session import MAX_RETURN_DEPTH
from .causes import Callers, decode_callers, topology, validate_callers, validate_paths
from .regression import (MAX_FRAMES, MAX_REPORT_BYTES, _check_line, _frame, _json,
                         _state, _trace_key, _trace_setup, _trace_shape, _trace_target)

VISIT_SCHEMA = "nil.visits.v1"
CALLER_SCHEMA = "nil.visits.v2"
PATH_SCHEMA = "nil.visits.v3"
ARITHMETIC_SCHEMA = "nil.visits.v4"
RETURN_SCHEMA = "nil.visits.v5"
CHAIN_SCHEMA = "nil.visits.v6"
RETURN_SCHEMAS = (RETURN_SCHEMA, CHAIN_SCHEMA)
CALCULATED_SCHEMAS = (ARITHMETIC_SCHEMA, *RETURN_SCHEMAS)
EXPLAINED_SCHEMAS = (CALLER_SCHEMA, PATH_SCHEMA, *CALCULATED_SCHEMAS)
VISIT_SCHEMAS = (VISIT_SCHEMA, *EXPLAINED_SCHEMAS)
MAX_DIFFERENCES = 128
# Empty bytes are never a JSON value. A missing local differs from a visible null.
_ABSENT = hashlib.sha256(b"").digest()
_WIDTH = len(_ABSENT)


def _digest(value):
    return hashlib.sha256(_json(value).encode("ascii")).digest()


def _encoded_size(count):
    return 4 * ((_WIDTH * count + 2) // 3)


def _decode(encoded, count):
    if not isinstance(encoded, str) or len(encoded) != _encoded_size(count):
        raise ValueError("Incomplete visit column")
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) != count * _WIDTH or base64.b64encode(raw).decode("ascii") != encoded:
        raise ValueError("Invalid visit column")
    return raw


def _fingerprint(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _row_size(row):
    # Base64 needs no JSON escaping. Measure the record without copying a
    # frame's worth of fingerprints into another large temporary string.
    columns = row["columns"]
    skeleton = dict(row, columns=dict.fromkeys(columns, ""))
    size = sum(map(len, columns.values()))
    for name in ("arithmetic", "numbers", "returns"):
        if name in row:
            size += len(row[name])
            skeleton[name] = ""
    return len(_json(skeleton)) + size


def validate_visits(report):
    """Require complete, portable columns before starting or advancing a guest."""
    _validate_visits(report)


def _validate_visits(report, rows=None):
    # An index takes ownership of checked immutable columns during this pass.
    # Comparisons and one-shot checks can still discard each column in turn.
    if (not isinstance(report, dict) or report.get("schema") not in VISIT_SCHEMAS
            or type(report.get("generation")) is not int or report["generation"] < 1
            or not isinstance(report.get("target"), dict) or not isinstance(report.get("frames"), list)
            or not 1 <= len(report["frames"]) <= MAX_FRAMES):
        raise ValueError("Invalid visit reference")
    target = report["target"]
    line = target.get("line")
    probe = None if line is not None else (target.get("function"), target.get("id"))
    if not isinstance(target.get("file"), str) or _trace_target(target["file"], line, probe) != target:
        raise ValueError("Invalid visit target")
    keys = {"schema", "generation", "target", "frames"}
    explained = report["schema"] in EXPLAINED_SCHEMAS
    calculations = report["schema"] in CALCULATED_SCHEMAS
    completed = report["schema"] in RETURN_SCHEMAS
    if report["schema"] == CHAIN_SCHEMA:
        depth = report.get("return_depth")
        if type(depth) is not int or not 2 <= depth <= MAX_RETURN_DEPTH:
            raise ValueError("Invalid completed return depth")
        keys.add("return_depth")
    elif "return_depth" in report:
        raise ValueError("Unexpected return depth")
    row_keys = {"probe_count", "columns", "state", "instructions", "exit_code", "stdout"}
    if explained:
        if probe is None or not _fingerprint(report.get("topology")):
            raise ValueError("Expected graph topology for explained visits")
        validate_callers(report.get("caller_table"))
        codebook = report["caller_table"]
        if report["schema"] == PATH_SCHEMA or calculations:
            validate_paths(report.get("caller_paths"), report.get("caller_depth"), codebook)
            codebook = report["caller_paths"]
            keys.update(("caller_depth", "caller_paths"))
        if calculations:
            arithmetic.validate_table(report)
            widths = arithmetic.widths(report)
            keys.add("calculation_table")
            row_keys.update(("numbers", "number_count", "arithmetic"))
        if completed:
            returns.validate_table(report)
            keys.add("return_table")
            row_keys.add("returns")
            used_groups = set()
        used_callers = set()
        keys.update(("caller_table", "topology"))
        row_keys.add("callers")
    if probe is not None:
        keys.add("graph")
        if not _fingerprint(report.get("graph")):
            raise ValueError("Missing graph fingerprint")
    if set(report) != keys:
        raise ValueError("Unexpected fields in visit reference")
    names = None
    size = len(_json(dict(report, frames=[]))) + 1
    for index, row in enumerate(report["frames"]):
        if (not isinstance(row, dict)
                or set(row) != row_keys
                or type(row["probe_count"]) is not int or not 0 <= row["probe_count"] <= _rerun.MAX_PROBE_STREAM
                or type(row["instructions"]) is not int or row["instructions"] < 0
                or type(row["exit_code"]) is not int or not _fingerprint(row["stdout"])
                or not isinstance(row["columns"], dict) or len(row["columns"]) > 128
                or not isinstance(row["state"], dict) or not all(map(_fingerprint, row["state"].values()))):
            raise ValueError(f"Invalid visit frame {index + 1}")
        codes = None
        if explained:
            codes = decode_callers(row, codebook, used_callers)
            if completed:
                returns.validate_frame(report, row, codes, used_groups, widths)
            elif calculations:
                arithmetic.validate_frame(widths, row, codes)
        if names is None:
            names = row["state"].keys()
            if names:
                _rerun.inspect(0, 0, names)
        elif row["state"].keys() != names:
            raise ValueError("Checkpoint selection changed between frames")
        columns = {}
        for name, encoded in row["columns"].items():
            if (not isinstance(name, str) or not name or len(name.encode()) > 128
                    or (probe is not None and not re.fullmatch("[1-9][0-9]*", name))):
                raise ValueError("Invalid visit column name")
            raw = _decode(encoded, row["probe_count"])
            if raw == _ABSENT * row["probe_count"]:
                raise ValueError("Empty visit column")
            if rows is not None:
                columns[name] = raw
        if rows is not None:
            rows.append((row["probe_count"], codes, MappingProxyType(columns)))
        size += _row_size(row) + bool(index)
        if size > MAX_REPORT_BYTES:
            raise ValueError("Visit reference exceeds 64 MiB")
    if not any(row["probe_count"] for row in report["frames"]):
        raise ValueError("Visit reference contains no observations")
    if completed and len(used_groups) != len(report["return_table"]):
        raise ValueError("Unused completed return group")
    if explained and len(used_callers) != len(codebook):
        raise ValueError("Unused visit caller")


def visit_matches(reference, frame, hit, values):
    """Check supplied observations against one visit, using one-based frame and hit.

    A missing input differs from a visible null. Matching is evidence of
    equal recorded values, not proof that a particular store took place.
    """
    validate_visits(reference)
    row = _frame_at(reference["frames"], frame)
    return _matches(row["probe_count"], hit, values, row["columns"], encoded=True)


def _frame_at(frames, frame):
    if type(frame) is not int or not 1 <= frame <= len(frames):
        raise ValueError("Visit frame out of range")
    return frames[frame - 1]


def _ordinal(count, hit):
    if type(hit) is not int or not 1 <= hit <= count:
        raise ValueError("Visit hit out of range")
    return hit - 1


def _matches(count, hit, values, columns, *, encoded=False):
    offset = _ordinal(count, hit) * _WIDTH
    if (not isinstance(values, dict) or not 1 <= len(values) <= 128
            or any(not isinstance(k, str) or not 1 <= len(k.encode()) <= 128 for k in values)):
        raise ValueError("Expected 1..128 named visit values")
    for key, value in values.items():
        if key not in columns:
            return False
        column = _decode(columns[key], count) if encoded else columns[key]
        if column[offset:offset + _WIDTH] != _digest(value):
            return False
    return True


@dataclass(frozen=True, eq=False, repr=False)
class VisitIndex:
    """Immutable, validated fingerprint columns for repeated one-based visit lookups."""

    reference: InitVar[dict]
    _rows: tuple = field(init=False)
    _meta: MappingProxyType = field(init=False)
    _target: MappingProxyType = field(init=False)
    _sites: tuple = field(init=False)
    _paths: tuple = field(init=False)

    def __post_init__(self, reference):
        rows = []
        _validate_visits(reference, rows)
        meta = dict(generation=reference["generation"], graph=reference.get("graph"))
        if "topology" in reference:
            meta["topology"] = reference["topology"]
        sites = tuple(MappingProxyType(dict(entry["site"])) for entry in reference.get("caller_table", ()))
        paths = tuple(map(tuple, reference.get("caller_paths", ())))
        object.__setattr__(self, "_rows", tuple(rows))
        object.__setattr__(self, "_meta", MappingProxyType(meta))
        object.__setattr__(self, "_target", MappingProxyType(dict(reference["target"])))
        object.__setattr__(self, "_sites", sites)
        object.__setattr__(self, "_paths", paths)

    def site(self, frame, hit):
        """Return fresh site dictionaries with observed callers nearest first."""
        count, codes, _ = _frame_at(self._rows, frame)
        pos = _ordinal(count, hit) * 2
        code = int.from_bytes(codes[pos:pos + 2], "big") if codes else 0
        path = (self._paths[code - 1] if self._paths else (code,)) if code else ()
        return dict(self._meta, target=dict(self._target), frame=frame, hit=hit,
                    callers=[dict(self._sites[i - 1]) for i in path])

    def matches(self, frame, hit, values):
        """Check a nonempty mapping of column names to observed values."""
        count, _, columns = _frame_at(self._rows, frame)
        return _matches(count, hit, values, columns)

    def resolve(self, frame, name, candidates):
        """Match at most 65,536 integer cursor candidates against a frame in visit order.

        An unavailable input or value outside the supplied set yields None.
        """
        count, _, columns = _frame_at(self._rows, frame)
        if not isinstance(name, str) or not 1 <= len(name.encode()) <= 128:
            raise ValueError("Expected a visit column name")
        known = {}
        for i, value in enumerate(candidates):
            if i >= _rerun.MAX_PROBE_STREAM or type(value) is not int:
                raise ValueError("Expected at most 65536 integer visit candidates")
            known[_digest(value)] = value
        column = columns.get(name)
        if column is None:
            return [None] * count
        return [known.get(column[pos:pos + _WIDTH]) for pos in range(0, len(column), _WIDTH)]


class _Differences:
    def __init__(self, limit, details):
        self.limit = limit
        self.details = details
        self.count = 0
        self.rows = []
        self.size = 0

    def add(self, frame, field, hit=None, names=None, values=None, explanation=None):
        self.count += 1
        if len(self.rows) >= self.limit:
            return
        row = dict(frame=frame, field=field)
        if explanation is not None:
            row["explanation"] = explanation
        if hit is not None:
            row["hit"] = hit
        if names:
            row["locals"] = sorted(names)
            if self.details and values is not None:
                row["actual"] = {k: values[k] for k in row["locals"] if k in values}
        self.size += len(_json(row)) + 1
        if self.size > MAX_REPORT_BYTES:
            raise ValueError("Visit differences exceed 64 MiB")
        self.rows.append(row)

    def compare(self, frame, hit, field, values, columns, *, callers=None, event=None):
        offset = (hit - 1) * _WIDTH
        changed = values.keys() - columns.keys()
        for name, data in columns.items():
            digest = _digest(values[name]) if name in values else _ABSENT
            if data[offset:offset + _WIDTH] != digest:
                changed.add(name)
        if changed:
            explanation = None
            if callers is not None and len(self.rows) < self.limit:
                # A missing preview is a coverage difference, not evidence that
                # a visible producer changed its value on a common path.
                common = {name for name in changed if name in values and name in columns
                          and columns[name][offset:offset + _WIDTH] != _ABSENT}
                pairs = None
                if callers.replay:
                    pairs = {name: (columns[name][offset:offset + _WIDTH].hex(), _digest(values[name]).hex())
                             for name in common}
                explanation = callers.explain(event, common, pairs)
                if common != changed and explanation["status"] == "traced":
                    explanation["status"] = "partial"
            self.add(frame, field, hit, changed, values, explanation)


def _append(columns, hit, values, remaining):
    # A local may first appear partway through a loop, or go out of scope.
    new = values.keys() - columns.keys()
    width = len(columns) + len(new)
    if width > 128 or width * _encoded_size(hit) > remaining:
        raise ValueError("Visit reference exceeds 128 columns or 64 MiB")
    for name in new:
        columns[name] = bytearray(_ABSENT * (hit - 1))
    for name, data in columns.items():
        data.extend(_digest(values[name]) if name in values else _ABSENT)


def capture_visits(vm, checkpoint=None, *, source, line=None, probe=None, frames=1, timeout=30):
    """Fingerprint every visible input at one site. Requires probe_stream, profile and stdout_limit.

    Select an entry-relative source with line=N or probe=(function, id).
    Enable probe_caller=True on the session for graph explanations on comparison.
    Add caller_depth=2..8 to follow unchanged forwarded parameters across calls.
    Add probe_arithmetic=True at depth 2..8 to compare observed calculation inputs.
    Include probe_returns=True to inspect completed numeric helper calls.
    Set return_depth=2..8 to trace calls made by those helpers.
    A checkpoint applies once at the start. Later frames carry state forward.
    The reference contains names and deterministic fingerprints. Keep it private.
    """
    target = _trace_target(source, line, probe)
    return _run(vm, checkpoint, target, frames, timeout)


def compare_visits(vm, reference, checkpoint=None, *, max_differences=8, details=False, retain=False, timeout=30):
    """Replay a reference by frame and ordinal. Count all changes and keep a bounded prefix.

    The result has a matched flag. With details=True only changed current inputs
    are included. Removed hits and missing fields have no current preview.
    Set retain=True to include a new fingerprint reference from this same run.
    As with capture_visits, at least one visit is required for a reference.
    """
    if type(max_differences) is not int or not 0 <= max_differences <= MAX_DIFFERENCES:
        raise ValueError(f"max_differences must be an integer from 0 to {MAX_DIFFERENCES}")
    if type(details) is not bool:
        raise ValueError("details must be a boolean")
    if type(retain) is not bool:
        raise ValueError("retain must be a boolean")
    validate_visits(reference)
    names = set(checkpoint.names) if checkpoint is not None else set()
    if reference["frames"][0]["state"].keys() != names:
        raise ValueError("Use the same checkpoint selection as the visit reference")
    return _run(vm, checkpoint, reference["target"], len(reference["frames"]), timeout,
                reference, _Differences(max_differences, details), retain=retain)


def _run(vm, checkpoint, target, frames, timeout, reference=None, diff=None, *, retain=False):
    location = _trace_setup(vm, target, frames, timeout)
    if not vm.probe_stream:
        raise ValueError("Enable probe_stream=True to compare all visits")
    if vm.probe_caller and "line" in target:
        raise ValueError("Caller explanations require a graph probe")
    if reference is not None:
        if vm.probe_caller != (reference["schema"] in EXPLAINED_SCHEMAS):
            raise ValueError("Use the same probe_caller setting as the visit reference")
        if vm.caller_depth != reference.get("caller_depth", 1):
            raise ValueError("Use the same caller_depth as the visit reference")
        if vm.probe_arithmetic != (reference["schema"] in CALCULATED_SCHEMAS):
            raise ValueError("Use the same probe_arithmetic setting as the visit reference")
        if vm.probe_returns != (reference["schema"] in RETURN_SCHEMAS):
            raise ValueError("Use the same probe_returns setting as the visit reference")
        if vm.return_depth != reference.get("return_depth", 1):
            raise ValueError("Use the same return_depth as the visit reference")
    save = reference is None or retain
    # Caller dictionaries and calculation IDs are local to each revision.
    # Feed both consumers the same event before the VM advances.
    def caller_stream(baseline):
        if vm.probe_caller:
            return Callers(baseline, vm.caller_depth, calculations=vm.probe_arithmetic, completed=vm.probe_returns)

    replay = caller_stream(reference) if reference is not None else None
    callers = caller_stream(None) if save else None
    recording = callers.recording if callers else None
    path = str(location["source"])
    key = _trace_key(target)
    field = "locals" if "line" in target else "values"
    start, generation = vm.run, vm.generation
    report = dict(schema=CALLER_SCHEMA if callers else VISIT_SCHEMA, generation=generation, target=dict(target), frames=[])
    if vm.caller_depth > 1:
        schema = ARITHMETIC_SCHEMA if vm.probe_arithmetic else PATH_SCHEMA
        report.update(schema=RETURN_SCHEMA if vm.probe_returns else schema, caller_depth=vm.caller_depth)
    if vm.return_depth > 1:
        report.update(schema=CHAIN_SCHEMA, return_depth=vm.return_depth)
    remaining = MAX_REPORT_BYTES - len(_json(report)) - 1
    counts = []
    instructions = 0

    def observe(event):
        nonlocal remaining
        if (event.get("source") != path or event.get("pid") != vm.pid
                or event.get("generation") != generation or event.get("run") != start + index):
            raise RuntimeError(f"Unexpected visit revision, run or source at {key}")
        if field == "locals":
            _check_line(event, key, target["line"])
        else:
            graph = _digest(_trace_shape(event, target, key)).hex()
            if "graph" not in report:
                report["graph"] = graph
                if vm.probe_caller:
                    report["topology"] = topology(event)
                    remaining -= len(',"topology":""') + len(report["topology"])
                remaining -= len(',"graph":""') + len(graph)
                if reference is not None and graph != reference["graph"]:
                    diff.add(index, "graph")
            elif report["graph"] != graph:
                raise RuntimeError(f"Graph slice changed during trace at {key}")
        hit, values = event["hit"], event[field]
        if callers is not None:
            callers.observe(event, remaining)
        if save:
            available = remaining - (callers.size if callers else 0)
            if recording:
                available -= recording.pending() + len(callers.table) * 3
            _append(columns, hit, values, available)
        if expected is None:
            return
        if replay is not None:
            replay.observe(event, remaining)
        if hit > expected["probe_count"]:
            diff.add(index, "added", hit, values.keys(), values)
        else:
            diff.compare(index, hit, field, values, baseline, callers=replay, event=event)

    for index in range(1, frames + 1):
        columns = {}
        expected = None
        if reference is not None:
            expected = reference["frames"][index - 1]
            baseline = {name: _decode(data, expected["probe_count"])
                        for name, data in expected["columns"].items()}
            if replay is not None:
                replay.start(expected)
        if callers is not None:
            callers.start(None)
        with vm.consume_probes(observe):
            frame, profile = _frame(vm, checkpoint if index == 1 else None, timeout, **location)
        location = {}
        if frame["generation"] != generation or frame["run"] != start + index:
            raise RuntimeError(f"Live revision or run changed during frame {index}")
        count = frame["probe_count"]
        counts.append(count)
        state = {name: _digest(slot).hex() for name, slot in _state(vm, checkpoint, timeout).items()}
        row = dict(probe_count=count, instructions=profile["totals"]["instructions"],
                   exit_code=profile["exit_code"], stdout=hashlib.sha256(frame["stdout"]).hexdigest(),
                   state=state)
        instructions += row["instructions"]
        if save:
            if callers is not None:
                row["callers"] = callers.encoded()
            if recording:
                recording.finish(row)
            row["columns"] = {name: base64.b64encode(data).decode("ascii")
                              for name, data in sorted(columns.items())}
            remaining -= _row_size(row) + (index > 1)
            if remaining < 0:
                raise ValueError("Visit reference exceeds 64 MiB")
            report["frames"].append(row)
        if expected is not None:
            for hit in range(count + 1, expected["probe_count"] + 1):
                diff.add(index, "removed", hit)
            for name in ("exit_code", "stdout"):
                if row[name] != expected[name]:
                    diff.add(index, name)
            changed = [name for name, value in state.items() if expected["state"][name] != value]
            if changed:
                diff.add(index, "state", names=changed)
    if save:
        if not any(counts):
            raise RuntimeError(f"No visits to {key} in {frames} frame(s)")
        if callers is not None:
            report["caller_table"] = callers.table
            if vm.caller_depth > 1:
                report["caller_paths"] = callers.paths
            if recording:
                report["calculation_table"] = [recording.table.get(i + 1, []) for i in range(len(callers.table))]
                remaining -= recording.size + max(0, len(callers.table) * 3 - 1)
                if recording.groups:
                    report["return_table"] = recording.groups.table
                    remaining -= recording.groups.size
            if remaining < callers.size:
                raise ValueError("Visit reference exceeds 64 MiB")
        if reference is None:
            return report
        validate_visits(report)
    result = dict(schema="nil.visit-diff.v1", generation=generation, target=target, frames=frames,
                  counts=counts, visits=sum(counts), instructions=instructions, matched=diff.count == 0,
                  difference_count=diff.count, differences=diff.rows,
                  omitted_differences=diff.count - len(diff.rows))
    if retain:
        result["reference"] = report
    return result
