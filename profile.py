"""Profile a trusted NIL program, or summarize, rank and compare saved captures offline."""
from __future__ import annotations

import argparse
from collections.abc import Mapping
import hashlib
import heapq
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from .editor import Source, _sdk_root


SCHEMA = "nil.profile.v1"
SUMMARY_SCHEMA = "nil.profile-summary.v1"
SORTS = {"time": "ns", "instructions": "instructions", "calls": "calls", "allocated": "allocated_bytes",
         "objects": "allocated_objects", "live": "live_bytes", "peak": "peak_bytes",
         "errors": "errors", "raises": "raises", "rethrows": "rethrows"}
_WORK = ("ns", "instructions", "raises", "rethrows", "runtime_errors", "errors")
_HEAP = ("allocated_bytes", "allocated_objects", "live_bytes", "peak_bytes")
_MAX_REPORT = 64 * 1024 * 1024
_ENTRY_HELP = ("provide one runnable Hivemind, Ny or Matrix source entry, "
               "use -I DIR for imports and -- before guest arguments")


def _read(path):
    with Path(path).open("rb") as stream:
        data = stream.read(_MAX_REPORT + 1)
    if len(data) > _MAX_REPORT:
        raise ValueError("profile exceeds 64 MiB")
    return json.loads(data)


def _sdk_tools(profiler):
    if profiler is None:
        sdk = _sdk_root()
        directory = sdk / "build/bin" if (sdk / "build/bin").is_dir() else sdk
        profiler = directory / ("nilprofile.exe" if os.name == "nt" else "nilprofile")
    profiler = Path(profiler).resolve(strict=True)
    tools = profiler.parent
    roots = [tools, tools.parent, tools.parent.parent]
    stdlib = next((p for root in roots for p in (root / "nilstd/src", root / "nilstd")
                   if p.is_dir()), None)
    return profiler, tools, stdlib


class _Sources:
    """Use one graph index per file. Never serialize program values."""

    def __init__(self, entry, assembler, stdlib, started, *, digests=None, keep_graphs=False):
        self.root = entry.parent
        self.assembler, self.started = assembler, started
        self.stdlib = stdlib.resolve() if stdlib else None
        self.cache = {}
        self.digests = digests
        self.graph_digests = {}
        self.graphs = {} if keep_graphs else None
        self.unresolved = []

    def _load(self, file):
        if not file:
            return "<vm>", {}
        path = Path(file).resolve()
        try:
            name = path.relative_to(self.root).as_posix()
        except ValueError:
            try:
                name = "nilstd/" + path.relative_to(self.stdlib).as_posix() if self.stdlib else file
            except ValueError:
                name = file
        nodes = {}
        if path.suffix.lower() == ".hvb":
            try:
                # A guest may write its own sources. Keep line numbers in
                # that case, without inventing IDs for an older image.
                def check():
                    stat = path.stat()
                    if max(stat.st_mtime_ns, stat.st_ctime_ns) >= self.started:
                        raise ValueError("changed source")
                if self.digests is None:
                    check()
                elif path not in self.digests:
                    raise ValueError("graph is outside the checked project")
                graph = Source(path, assembler=self.assembler)
                if self.digests is None:
                    check()
                elif hashlib.sha256(bytes(graph)).hexdigest() != self.digests[path]:
                    raise ValueError("graph changed during inspection")
                # A lowered branch can emit instructions at the beginning
                # of an arm as well as at the owning graph operation. Fold
                # both addresses into that operation, even for nested arms.
                owners = []
                for n in graph._nodes:
                    while owners and n["offset"] >= owners[-1]["end"]:
                        owners.pop()
                    line = n["offset"] + 1
                    if "id" in n:
                        owners.append(n)
                        op = n["name"][2:]
                        detail = {}
                        if op in ("binary", "unary", "call", "apply", "invoke", "method", "do_method"):
                            detail = graph._details(n)
                        nodes[line] = {"line": line, "function": n["function"],
                                       "id": n["id"], "op": op, **detail}
                    elif n["name"] == "g_region" and owners:
                        nodes[line] = nodes[owners[-1]["offset"] + 1]
                if self.digests is not None:
                    # Resolve IDs against the bytes checked by the live build.
                    # Two distinct paths can share a displayed source name.
                    digest = self.digests[path]
                    if self.graph_digests.setdefault(name, digest) != digest:
                        self.graph_digests[name] = None
                    if self.graphs is not None:
                        self.graphs[file] = graph
            except (KeyError, OSError, ValueError, subprocess.TimeoutExpired):
                self.unresolved.append(name)
                nodes.clear()
        return name, nodes

    def location(self, file, line):
        if file not in self.cache:
            self.cache[file] = self._load(file)
        name, nodes = self.cache[file]
        return {"file": name, "line": line, "function": None, "id": None, "op": None,
                **nodes.get(line, {})}


def _finish_timing(report, packet):
    """The private row format keeps an ns slot. Publish only measured data."""
    if packet.get("timing", True) is True:
        return report
    totals = report["totals"]
    if (packet["timing"] is not False or totals["ns"] != 0 or
            report["untimed_instructions"] != totals["instructions"]):
        raise ValueError("inconsistent counts-only timing information")
    report["timing"] = False
    del totals["ns"]
    for row in report["sites"]:
        del row["ns"]
    return report


def _merge(raw, memory, sources):
    if (memory.get("schema") != "aperture.memory.v1" or memory.get("route") != "vm"
            or memory.get("errors") or memory.get("status") == "profile_error"):
        raise RuntimeError("incomplete Aperture memory capture")
    sites = {}
    # An older worker omits call counts. Keep that distinct from measured zero.
    measured = bool(raw["sites"]) and "calls" in raw["sites"][0]
    work = _WORK + (("calls",) if measured else ())

    def site(row):
        location = sources.location(row["file"], row["line"])
        key = (row["file"], location["line"])
        if key not in sites:
            sites[key] = {**location, **dict.fromkeys(work + _HEAP, 0)}
        return sites[key]

    for row in raw["sites"]:
        current = site(row)
        for k in ("ns", "instructions", "raises", "rethrows"):
            current[k] += row[k]
        if ("calls" in row) != measured:
            raise ValueError("incomplete call counters")
        if measured:
            current["calls"] += row["calls"]
        # Typed rethrows lower to FAULT_RAISE, opaque ones to FAULT_RETHROW.
        if current["op"] == "rethrow":
            current["rethrows"] += current["raises"]
            current["raises"] = 0
        current["runtime_errors"] += row["errors"]
        current["errors"] += row["raises"] + row["rethrows"] + row["errors"]

    for row in memory["sites"]:
        current = site(row)
        for k in ("allocated_bytes", "allocated_objects", "live_bytes"):
            current[k] += row[k]
        # Separate allocation kinds at one site may peak at different times.
        # Expose an interval when a single exact peak cannot be reconstructed.
        largest = max(current["peak_bytes"], row["peak_bytes"])
        upper = current.get("peak_upper_bytes", current["peak_bytes"]) + row["peak_bytes"]
        current["peak_bytes"] = max(largest, current["live_bytes"])
        if upper > current["peak_bytes"]:
            current["peak_upper_bytes"] = upper
        else:
            current.pop("peak_upper_bytes", None)

    rows = list(sites.values())
    totals = {k: sum(row[k] for row in rows) for k in work}
    totals.update(memory["totals"])
    report = {"schema": SCHEMA, "status": raw["status"], "exit_code": raw["exit_code"],
              "totals": totals, "untimed_instructions": raw["untimed_instructions"],
              "memory": {"measurement": memory["measurement"], "collections": memory["collections"],
                         "site_limit_reached": memory["site_limit_reached"],
                         "excluded_sessions": memory["excluded_sessions"]},
              "unresolved_graphs": sources.unresolved, "sites": rows}
    return _finish_timing(report, raw)


def capture(entry, *, includes=(), args=(), timeout=180, profiler=None, counts_only=False):
    """Compile and execute a trusted entry once. Return all measured sites."""
    if type(counts_only) is not bool:
        raise TypeError("counts_only must be a boolean")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    entry = Path(entry).resolve(strict=True)
    if entry.suffix.lower() not in (".hvb", ".ny", ".matrix", ".mat"):
        raise ValueError(_ENTRY_HELP + ". Compiled .nil images are unsupported")
    worker, tools, stdlib = _sdk_tools(profiler)
    sources = _Sources(entry, tools / "nilassembler", stdlib, time.time_ns())
    with tempfile.TemporaryDirectory(prefix="nil-profile-") as folder:
        root = Path(folder)
        program, timing, memory = (root / n for n in ("image.nil", "time.json", "heap.json"))
        cmd = [tools / "nilcompiler", "--quiet", "--no-bundle", "--debug-info", "--emit-binary-nil"]
        for path in (*includes, entry.parent, stdlib):
            if path is not None:
                cmd.extend(("-I", path))
        env = dict(os.environ)
        env.pop("NIL_MEMORY_PROFILE", None)
        compiled = subprocess.run([*cmd, entry, "-o", program], timeout=timeout, env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        if compiled.returncode:
            raise RuntimeError("compilation failed; check the entry and imports with nilcompiler")
        env["NIL_MEMORY_PROFILE"] = str(memory)
        mode = "--capture-counts" if counts_only else "--capture"
        ran = subprocess.run([worker, mode, timing, program, "--", *args],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=timeout, env=env)
        if ran.returncode or not memory.is_file() or not timing.is_file():
            raise RuntimeError("VM capture failed before a complete report was available")
        raw = _read(timing)
        expected_timing = not counts_only
        if raw.get("timing", True) is not expected_timing:
            raise ValueError("unexpected worker timing mode")
        return _merge(raw, _read(memory), sources)


FRAME_SCHEMA = "nil.frame-profile.v1"
_FRAME_FIELDS = ("ns", "instructions", "allocated_bytes", "allocated_objects", "raises", "rethrows")
_BOUNDARY_FIELDS = ("elapsed_ns", "live_bytes", "live_objects", "collections")


class _Frame:
    """Resolve a window against its accepted image, even after an overlapping save."""

    def __init__(self, sources, event):
        self.sources = sources
        self.identity = {key: event[key] for key in ("pid", "generation", "run")}
        self.sites = {}
        self.end = None
        self.count = 0
        self.measured_calls = None

    def consume(self, event):
        if self.end is not None or any(event[k] != v for k, v in self.identity.items()):
            raise ValueError("unexpected live profile sequence")
        if self.measured_calls is None:
            self.measured_calls = "calls" in event
        if self.measured_calls != ("calls" in event):
            raise ValueError("incomplete live call counters")
        if event["event"] == "profile_end":
            self.end = event
            return
        file = event["file"]
        calls = event.get("calls")
        if self.measured_calls and (not isinstance(calls, list) or len(calls) != len(event["rows"])):
            raise ValueError("invalid live call counters")
        for i, row in enumerate(event["rows"]):
            self.count += 1
            if (self.count > 16384 or len(row) != 7 or
                    any(type(v) is not int or v < 0 for v in row)):
                raise ValueError("invalid live profile counters")
            location = self.sources.location(file, row[0])
            key = (file, location["line"])
            if key not in self.sites:
                self.sites[key] = {**location, **dict.fromkeys(_FRAME_FIELDS, 0)}
            site = self.sites[key]
            for name, value in zip(_FRAME_FIELDS, row[1:]):
                site[name] += value
            if self.measured_calls:
                if type(calls[i]) is not int or not 0 <= calls[i] <= row[2]:
                    raise ValueError("invalid live call counter")
                site["calls"] = site.get("calls", 0) + calls[i]

    def finish(self, waiting):
        if self.end is None or any(waiting[k] != v for k, v in self.identity.items()):
            raise ValueError("missing profile for live frame")
        rows = list(self.sites.values())
        for row in rows:
            if row["op"] == "rethrow":
                row["rethrows"] += row["raises"]
                row["raises"] = 0
            row["errors"] = row["raises"] + row["rethrows"]
        totals = {k: sum(row[k] for row in rows) for k in (*_FRAME_FIELDS, "errors")}
        if self.measured_calls:
            totals["calls"] = sum(row["calls"] for row in rows)
            if type(self.end["calls"]) is not int or self.end["calls"] != totals["calls"]:
                raise ValueError("live call total does not match its sites")
        report = {"schema": FRAME_SCHEMA, **self.identity, "sites": rows,
                  "status": "completed", "exit_code": waiting.get("exitCode", 0),
                  "totals": totals, "untimed_instructions": self.end["untimed_instructions"],
                  "truncated": self.end["truncated"],
                  "unresolved_graphs": self.sources.unresolved}
        if self.sources.graph_digests:
            report["graph_digests"] = {
                name: self.sources.graph_digests[name]
                for name in dict.fromkeys(row["file"] for row in rows)
                if self.sources.graph_digests.get(name)}
        if any(k in self.end for k in _BOUNDARY_FIELDS):
            report["boundary"] = {k: _counter(self.end.get(k)) for k in _BOUNDARY_FIELDS}
        return _finish_timing(report, self.end)


def _check_report(report):
    if (not isinstance(report, dict) or report.get("schema") not in (SCHEMA, FRAME_SCHEMA)
            or not isinstance(report.get("sites"), list) or "sort" in report
            or any(not isinstance(row, dict) for row in report["sites"])
            or not isinstance(report.get("totals"), dict)
            or type(report.get("timing", True)) is not bool):
        raise ValueError("expected a full capture, not a ranked view")
    if report.get("timing") is False and (
            "ns" in report["totals"] or "instructions" not in report["totals"] or
            report.get("untimed_instructions") != report["totals"]["instructions"] or
            any("ns" in row for row in report["sites"])):
        raise ValueError("inconsistent counts-only profile")


def save(path, report):
    """Write a complete live frame or standalone capture to a new private file."""
    _check_report(report)
    _save(path, report)


def read(path):
    """Load a saved capture without executing the program or opening its sources."""
    report = _read(path)
    _check_report(report)
    return report


def _counter(value):
    if type(value) is not int or not 0 <= value < (1 << 64):
        raise ValueError("invalid profile counter")
    return value


def summary(report):
    """Return aggregate measurements only. Never copy source or session metadata."""
    _check_report(report)
    schema, status = report["schema"], report.get("status")
    if (type(schema) is not str or type(status) is not str or type(report.get("exit_code")) is not int or
            status not in ("completed", "fault", "error")):
        raise ValueError("invalid profile status")
    timing = report.get("timing", True)
    raw = report["totals"]
    # Construct a new object from known counters. Future extensions to the
    # private capture must be reviewed before being included in this export.
    fields = ("instructions", "raises", "rethrows", "errors", "allocated_bytes", "allocated_objects")
    if timing:
        fields += ("ns",)
    if "calls" in raw:
        fields += ("calls",)
    if schema == FRAME_SCHEMA:
        truncated = report.get("truncated")
    else:
        memory = report.get("memory")
        truncated = memory.get("site_limit_reached") if isinstance(memory, dict) else None
        fields += ("runtime_errors", "live_bytes", "live_objects", "peak_bytes", "peak_objects",
                   "freed_bytes", "freed_objects", "resizes")
    if type(truncated) is not bool:
        raise ValueError("invalid profile truncation flag")
    totals = {name: _counter(raw.get(name)) for name in fields}
    untimed = _counter(report.get("untimed_instructions"))
    if (untimed > totals["instructions"] or totals.get("calls", 0) > totals["instructions"] or
            totals["errors"] != totals["raises"] + totals["rethrows"] + totals.get("runtime_errors", 0)):
        raise ValueError("inconsistent profile counters")
    # Reconcile the work we can add. Aperture's heap totals include sites
    # beyond its row limit, and individual allocation peaks can overlap.
    additive = fields if schema == FRAME_SCHEMA else (*_WORK, "calls")
    for name in additive:
        if name in totals and sum(_counter(row.get(name)) for row in report["sites"]) != totals[name]:
            raise ValueError("profile totals disagree with recorded sites")
    return {"schema": SUMMARY_SCHEMA, "capture": schema, "status": status,
            "timing": timing, "truncated": truncated, "untimed_instructions": untimed,
            "totals": totals}


def save_summary(path, report):
    """Write only the aggregate export to a new private file."""
    _save(path, summary(report))


def _metric(profile, sort, limit):
    if sort not in SORTS:
        raise ValueError("unknown profile ranking")
    if type(limit) is not int or not 1 <= limit <= 128:
        raise ValueError("limit must be an integer from 1 to 128")
    _check_report(profile)
    if sort == "time" and not profile.get("timing", True):
        raise ValueError("counts-only profile has no timing data")
    if profile["schema"] == FRAME_SCHEMA and sort in ("peak", "live"):
        raise ValueError("retained and peak bytes require a standalone capture")
    if sort == "calls" and ("calls" not in profile["totals"] or
                            any("calls" not in row for row in profile["sites"])):
        raise ValueError("capture has no complete call counts; record a new profile")
    return SORTS[sort]


def rank(profile, *, sort=None, limit=10, graph_only=False, function=None):
    """Return a bounded view. Totals always describe the entire execution."""
    if sort is None:
        sort = "instructions" if isinstance(profile, dict) and profile.get("timing") is False else "time"
    metric = _metric(profile, sort, limit)
    rows = [r for r in profile["sites"] if (not graph_only or r["id"] is not None)
            and (function is None or r["function"] == function)
            and (sort in ("time", "instructions") or r[metric] > 0)]
    rows.sort(key=lambda r: (-r[metric], r["file"], r["line"]))
    return {**profile, "sort": sort, "total": len(rows),
            "truncated": len(rows) > limit or profile.get("truncated", False),
            "sites": rows[:limit]}


def _index(profile, metric):
    rows = profile["sites"]
    if (profile.get("truncated") or profile.get("unresolved_graphs") or
            profile.get("site_count", len(rows)) != len(rows) or
            profile.get("memory", {}).get("site_limit_reached")):
        raise ValueError("expected complete captures with resolved graphs")
    result = {}
    total = 0
    for row in rows:
        value = row[metric]
        if type(value) is not int or value < 0:
            raise ValueError("invalid profile counter")
        total += value
        if row["id"] is None:
            continue
        key = (row["file"], row["function"], row["id"])
        if key in result:
            raise ValueError("duplicate graph identity in capture")
        if metric == "peak_bytes" and "peak_upper_bytes" in row:
            raise ValueError("some graph peaks are intervals, compare allocated or live bytes")
        result[key] = row
    # The program peak is simultaneous. Individual sites can peak at different times.
    if metric != "peak_bytes" and total != profile["totals"][metric]:
        raise ValueError("profile counters do not match the capture total")
    return result


def _paired_sites(before, after, metric, renames):
    """Translate only explicit one-to-one moves between recorded graph names."""
    if before is None:
        if renames is not None:
            raise ValueError("graph renames require two captures")
        return {}, _index(after, metric), {}
    if before["schema"] != after["schema"]:
        raise ValueError("compare two live frames or two standalone captures")
    old, new = _index(before, metric), _index(after, metric)
    if renames is None:
        return old, new, {}
    if not isinstance(renames, Mapping) or len(renames) > 128:
        raise ValueError("expected a mapping of at most 128 graph renames")
    moves = dict(renames)
    if not moves:
        return old, new, {}
    left = {key[0] for key in old}
    right = {key[0] for key in new}
    for source, target in moves.items():
        if not (isinstance(source, str) and source and isinstance(target, str) and target
                and source in left and source not in right and target in right and target not in left):
            raise ValueError("rename requires a before-only and an after-only graph file as captured")
    if len(set(moves.values())) != len(moves):
        raise ValueError("graph renames must have distinct destinations")
    paired = {(moves.get(file, file), name, node): row for (file, name, node), row in old.items()}
    return paired, new, {"renames": moves}


def compare(before, after, *, sort="instructions", limit=10, function=None, renames=None):
    """Rank graph changes by stable ID, optionally mapping old file names to new ones."""
    metric = _metric(before, sort, limit)
    _metric(after, sort, limit)
    old, new, moves = _paired_sites(before, after, metric, renames)
    changes = []
    for key in old.keys() | new.keys():
        file, name, node = key
        if function is not None and name != function:
            continue
        left, right = old.get(key, {}), new.get(key, {})
        previous, current = left.get(metric, 0), right.get(metric, 0)
        if current != previous:
            changes.append({"file": file, "function": name, "id": node,
                            "before_op": left.get("op"), "after_op": right.get("op"),
                            "before": previous, "after": current, "delta": current - previous})
    changes.sort(key=lambda r: (-abs(r["delta"]), r["file"], r["function"], r["id"]))
    previous, current = before["totals"][metric], after["totals"][metric]
    return {"schema": "nil.profile-diff.v1", "capture": before["schema"], "sort": sort, **moves,
            "metric": metric, "before": previous, "after": current, "delta": current - previous,
            "total": len(changes), "truncated": len(changes) > limit, "changes": changes[:limit]}


def call_targets(report, *, before=None, function=None, limit=10, include_unchanged=False):
    """Group VM calls by graph target spelling, even after regeneration changes IDs."""
    if type(include_unchanged) is not bool or (include_unchanged and before is None):
        raise ValueError("include_unchanged must be a boolean and requires a comparison when enabled")

    def counts(profile):
        _metric(profile, "calls", limit)
        if profile["schema"] != report["schema"]:
            raise ValueError("compare two live frames or two standalone captures")
        totals = {}
        for row in _index(profile, "calls").values():
            if function is not None and row["function"] != function:
                continue
            target = row.get("target")
            if target and row["calls"]:
                totals[target] = totals.get(target, 0) + row["calls"]
        return totals

    new = counts(report)
    if before is None:
        rows = [{"target": name, "calls": count} for name, count in new.items()]
        rows.sort(key=lambda r: (-r["calls"], r["target"]))
        summary = {"calls": sum(new.values())}
    else:
        old = counts(before)
        rows = []
        unchanged = 0
        for name in old.keys() | new.keys():
            previous, current = old.get(name, 0), new.get(name, 0)
            if previous == current:
                unchanged += 1
            if previous != current or include_unchanged:
                rows.append({"target": name, "before": previous, "after": current,
                             "delta": current - previous})
        rows.sort(key=lambda r: (-abs(r["delta"]), 0 if r["delta"] else -r["after"], r["target"]))
        previous, current = sum(old.values()), sum(new.values())
        summary = {"before": previous, "after": current, "delta": current - previous,
                   "unchanged": unchanged}
    return {"schema": "nil.call-targets.v1", "capture": report["schema"], **summary,
            "total": len(rows), "truncated": len(rows) > limit, "targets": rows[:limit]}


def by_function(report, *, before=None, sort=None, limit=10, renames=None):
    """Rank exclusive graph work by source file and function, independent of node IDs."""
    if sort is None:
        counts = isinstance(report, dict) and report.get("timing") is False
        sort = "instructions" if counts or before is not None else "time"
    if sort == "peak":
        raise ValueError("per-site peaks cannot be added across a function")
    metric = _metric(report, sort, limit)
    if before is not None:
        _metric(before, sort, limit)
    left, right, moves = _paired_sites(before, report, metric, renames)

    def group(profile, sites):
        total = _counter(profile["totals"].get(metric))
        groups = {}
        # Validate the whole capture before grouping. Non-graph sites (host
        # languages and VM work) are included in total and omitted by _index.
        for (file, name, node), row in sites.items():
            if not (isinstance(file, str) and file and isinstance(name, str) and name):
                raise ValueError("invalid graph function identity")
            _counter(node)
            if row[metric]:
                key = file, name
                groups[key] = groups.get(key, 0) + row[metric]
        return groups, total, total - sum(groups.values())

    def values(previous, current):
        if before is None:
            return {metric: current}
        return {"before": previous, "after": current, "delta": current - previous}

    new, current, unassigned = group(report, right)
    if before is None:
        old, previous, prior_unassigned = {}, 0, 0
        scores = new
    else:
        old, previous, prior_unassigned = group(before, left)
        scores = {key: new.get(key, 0) - old.get(key, 0) for key in old.keys() | new.keys()
                  if old.get(key, 0) != new.get(key, 0)}
    keys = heapq.nsmallest(limit, scores, key=lambda key: (-abs(scores[key]), key))
    rows = [{"file": key[0], "function": key[1], **values(old.get(key, 0), new.get(key, 0))}
            for key in keys]
    return {"schema": "nil.profile-functions.v1", "capture": report["schema"], **moves,
            "sort": sort, "metric": metric, **values(previous, current),
            "unattributed": values(prior_unassigned, unassigned),
            "total": len(scores), "truncated": len(scores) > limit, "functions": rows}


def _save(path, report):
    # Regression records can contain visible values and guest output.
    data = json.dumps(report, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if len(data) > _MAX_REPORT:
        raise ValueError("profile exceeds 64 MiB")
    with open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        stream.write(data)


class _Parser(argparse.ArgumentParser):
    private_errors = False

    def error(self, message):
        if self.private_errors:
            message = "invalid --summary arguments, see nilprofile --help"
        self.exit(2, json.dumps({"error": message}) + "\n")


def main(argv=None, *, profiler=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--regress"]:
        from .regress import main as regress
        # Use the SDK belonging to the invoked binary for an installed package.
        sdk = Path(profiler).resolve().parent if profiler else None
        if sdk and not (sdk / "hive.zip").is_file():
            sdk = None
        return regress(argv[1:], sdk=sdk, prog="nilprofile --regress")
    parser = _Parser(prog="nilprofile", description=__doc__, allow_abbrev=False,
                     epilog="For graph or source-line regression run nilprofile --regress --help. "
                            "Pass program arguments after --. Runs trusted programs with normal file effects.")
    parser.add_argument("entry", type=Path, nargs="?",
                        help="one runnable Hivemind, Ny or Matrix source (compiled .nil unsupported)")
    parser.add_argument("-I", dest="includes", action="append", default=[], help="add import directory")
    parser.add_argument("--save", type=Path, help="save all sites (only totals with --summary) to a new file")
    parser.add_argument("--summary", action="store_true",
                        help="output only aggregate measurements, excluding source and session identifiers")
    parser.add_argument("--counts-only", action="store_true", help="skip per-instruction timing")
    parser.add_argument("--read", type=Path, help="rank a saved file without executing code")
    parser.add_argument("--compare", type=Path, metavar="BEFORE",
                        help="with --read AFTER, show graph deltas from BEFORE")
    parser.add_argument("--rename", nargs=2, action="append", metavar=("OLD", "NEW"),
                        help="pair exact graph file names in node or function comparisons (repeatable)")
    parser.add_argument("--sort", choices=SORTS, help="rank by time (instructions for comparisons or counts-only)")
    parser.add_argument("--limit", type=int, help="show 1 to 128 sites (default 10)")
    parser.add_argument("--graph-only", action="store_true", help="only rank sites with graph IDs")
    parser.add_argument("--by-target", action="store_true",
                        help="group named graph calls by target, showing only changed counts on comparison")
    parser.add_argument("--include-unchanged", action="store_true",
                        help="with --by-target --compare, also list targets with equal counts")
    parser.add_argument("--by-function", action="store_true",
                        help="sum an additive metric by graph file and function, showing other work separately")
    parser.add_argument("--function", help="only rank nodes of this graph function")
    parser.add_argument("--timeout", type=float, help="seconds per compile or run (default 180)")
    cut = argv.index("--") if "--" in argv else len(argv)
    parser.private_errors = "--summary" in argv[:cut]
    opts, extra = parser.parse_known_args(argv[:cut])
    if extra:
        if opts.entry is not None and not extra[0].startswith("-"):
            parser.error(_ENTRY_HELP)
        parser.error("unrecognized arguments: " + " ".join(extra))
    parser.private_errors = False
    if opts.summary and (opts.sort or opts.limit is not None or opts.graph_only or opts.by_target or opts.by_function
                         or opts.function is not None or opts.compare or opts.rename or opts.include_unchanged):
        parser.error("--summary cannot filter, rank or compare sites")
    if opts.limit is None:
        opts.limit = 10
    if not 1 <= opts.limit <= 128:
        parser.error("--limit must be between 1 and 128")
    if (opts.entry is None) == (opts.read is None):
        parser.error("provide one source entry or --read")
    if opts.compare is not None and opts.read is None:
        parser.error("--compare requires --read AFTER")
    renames = None
    if opts.rename:
        if opts.compare is None or opts.by_target:
            parser.error("--rename requires a node or function comparison")
        renames = dict(opts.rename)
        if len(renames) != len(opts.rename):
            parser.error("--rename requires distinct source names")
    if opts.include_unchanged and not (opts.by_target and opts.compare):
        parser.error("--include-unchanged requires --by-target and --compare")
    if opts.by_function and (opts.by_target or opts.graph_only or opts.function is not None):
        parser.error("--by-function cannot be combined with --by-target, --graph-only or --function")
    if opts.by_function and opts.sort == "peak":
        parser.error("--by-function cannot sum per-site peaks")
    if opts.by_target and opts.sort not in (None, "calls"):
        parser.error("--by-target supports only --sort calls")
    if opts.counts_only and (opts.read is not None or opts.sort == "time"):
        parser.error("--counts-only requires a new capture without --sort time")
    try:
        if opts.save is not None and os.path.lexists(opts.save):
            parser.error("choose a new --save file")
        if opts.read is not None:
            if opts.includes or (opts.save and not opts.summary) or opts.timeout is not None or cut < len(argv):
                parser.error("--read cannot take compilation or execution options")
            report = read(opts.read)
        else:
            report = capture(opts.entry, profiler=profiler, includes=opts.includes, counts_only=opts.counts_only,
                             args=argv[cut + 1:], timeout=180 if opts.timeout is None else opts.timeout)
            if opts.save is not None and not opts.summary:
                save(opts.save, report)
        failed = report["status"] != "completed" or report["exit_code"] != 0
        if opts.summary:
            result = summary(report)
            if opts.save is not None:
                _save(opts.save, result)
        elif opts.by_target:
            result = call_targets(report, before=read(opts.compare) if opts.compare else None,
                                  limit=opts.limit, function=opts.function,
                                  include_unchanged=opts.include_unchanged)
        elif opts.by_function:
            result = by_function(report, before=read(opts.compare) if opts.compare else None,
                                 sort=opts.sort, limit=opts.limit, renames=renames)
        elif opts.compare is not None:
            result = compare(read(opts.compare), report, sort=opts.sort or "instructions",
                             limit=opts.limit, function=opts.function, renames=renames)
        else:
            result = rank(report, sort=opts.sort, limit=opts.limit,
                          graph_only=opts.graph_only, function=opts.function)
        print(json.dumps(result, separators=(",", ":"), allow_nan=False))
        return int(failed)
    except subprocess.TimeoutExpired:
        print(json.dumps({"error": "compilation or VM execution timed out"}), file=sys.stderr)
    except (ValueError, OSError, RuntimeError, TypeError, KeyError, OverflowError, IndexError) as error:
        message = "could not produce profile summary" if opts.summary else str(error)
        print(json.dumps({"error": message}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
