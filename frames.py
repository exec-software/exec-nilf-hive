"""Bounded, read-only queries over completed live VM profiles."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
import re


# Bound both the number of frames and the cost of unusually wide images.
_MAX_FRAMES = 120
_MAX_SITES = 16384
_MAX_GROUPS = 65536
_MAX_NAMES = 4 * 1024 * 1024


@dataclass(frozen=True)
class _Sample:
    run: int
    totals: dict
    groups: dict
    targets: dict
    names: int
    error: str = ""
    origins: dict = None
    origin_error: str = ""

    @property
    def entries(self):
        return len(self.groups) + len(self.targets) + (len(self.origins) if self.origins else 0)


def _origin_maps(origins):
    if origins is None:
        return {}
    from .origins import OriginMap

    if not isinstance(origins, Mapping) or not origins:
        raise ValueError("origins must map graph filenames to bound origin maps")
    index = {}
    count = names = 0
    for file, maps in origins.items():
        if not isinstance(file, str) or not file.lower().endswith(".hvb"):
            raise ValueError("expected an exact .hvb profile filename")
        versions = index[file] = {}
        names += len(file.encode())
        for bound in maps if isinstance(maps, tuple) else (maps,):
            if not isinstance(bound, OriginMap):
                raise TypeError("expected a bound OriginMap or a tuple of maps")
            digest = bound.digest
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("invalid origin map digest")
            if digest in versions:
                raise ValueError(f"duplicate origin map for {file}")
            count += 1
            names += len(digest)
            if count > _MAX_GROUPS or names > _MAX_NAMES:
                raise ValueError("origin map index exceeds the history limit")
            versions[digest] = bound
        if not versions:
            raise ValueError("expected at least one origin map per graph")
    return index


def _origin_sites(report, maps, selected):
    """Resolve one snapshot per measured file before joining its node IDs."""
    digests = report.get("graph_digests")
    for row in report["sites"]:
        file = row["file"]
        if file not in maps:
            continue
        if file not in selected:
            digest = digests.get(file) if isinstance(digests, dict) else None
            if not isinstance(digest, str):
                raise ValueError(f"missing graph digest for {file}")
            if digest not in maps[file]:
                raise ValueError(f"origin map does not match the graph digest for {file}")
            selected[file] = maps[file][digest]
        if row["id"] is None:
            continue
        point = selected[file].locate(row["function"], row["id"])
        if point is None:
            continue
        yield (file, row["function"], point["path"], point["helper"], point["line"]), row


def _origin_groups(report, maps, fields, group_limit, name_limit):
    groups, names = {}, 0
    for key, row in _origin_sites(report, maps, {}):
        if key not in groups:
            names += sum(len(part.encode()) for part in key[:-1])
            if names > name_limit or len(groups) >= group_limit:
                raise ValueError("origin groups exceed the history limit")
            groups[key] = dict.fromkeys(fields, 0)
        costs = groups[key]
        for metric in costs:
            costs[metric] += row[metric]
    return groups, names


def _collapse(report, maps):
    from .profile import _BOUNDARY_FIELDS, _counter, _index, summary

    # Check every original counter, including rows outside the requested
    # ranking. A compact report must never mistake missing sites for zero.
    if len(report["sites"]) > _MAX_SITES:
        raise ValueError("too many live frame sites")
    totals = summary(report)["totals"]
    _index(report, "instructions")
    groups, targets = {}, {}
    names = 0
    for row in report["sites"]:
        if (row["errors"] != row["raises"] + row["rethrows"] or
                ("calls" in totals and row["calls"] > row["instructions"])):
            raise ValueError("inconsistent frame site counters")
        file = row["file"]
        name = row["function"] if row["id"] is not None else None
        if not isinstance(file, str) or not file:
            raise ValueError("invalid frame source")
        if row["id"] is not None:
            _counter(row["id"])
            if not isinstance(name, str) or not name:
                raise ValueError("invalid frame function")
        key = file, name
        if key not in groups:
            groups[key] = dict.fromkeys(totals, 0)
            names += len(file.encode()) + len((name or "").encode())
        costs = groups[key]
        for metric in costs:
            costs[metric] += row[metric]
        # Retain just the measured dispatch count for each graph target.
        # Source rows, node IDs and untaken calls stay out of this index.
        if name is not None and file != "<vm>" and "calls" in totals and row["calls"]:
            target = row.get("target")
            if target is not None and not isinstance(target, str):
                raise ValueError("invalid graph call target")
            if target:
                key = file, name, target
                if key not in targets:
                    names += sum(len(part.encode()) for part in key)
                targets[key] = targets.get(key, 0) + row["calls"]
        if names > _MAX_NAMES or len(groups) + len(targets) > _MAX_GROUPS:
            raise ValueError("frame groups exceed the history limit")
    origins, origin_error = None, ""
    if maps:
        # A stale map invalidates only the optional origin attribution.
        try:
            origins, extra = _origin_groups(report, maps, totals,
                                            _MAX_GROUPS - len(groups) - len(targets),
                                            _MAX_NAMES - names)
            names += extra
        except ValueError as exc:
            origin_error = str(exc)
    if "boundary" in report:
        totals.update({k: _counter(report["boundary"].get(k)) for k in _BOUNDARY_FIELDS})
    totals["untimed_instructions"] = report["untimed_instructions"]
    return _Sample(report["run"], totals, groups, targets, names,
                   origins=origins, origin_error=origin_error)


class _Frames:
    """One generation. Never retain the full per-node reports."""

    def __init__(self):
        self.samples = deque()
        self.groups = self.names = 0

    def add(self, sample):
        self.samples.append(sample)
        self.groups += sample.entries
        self.names += sample.names
        while (len(self.samples) > _MAX_FRAMES or self.groups > _MAX_GROUPS
               or self.names > _MAX_NAMES):
            old = self.samples.popleft()
            self.groups -= old.entries
            self.names -= old.names


class _Completed(dict):
    """The v1 mapping remains serializable. Query the window as it was at receipt."""

    def __init__(self, report, window):
        super().__init__(report)
        self._snapshot = window._snapshot()

    def __call__(self, **options):
        return _report(*self._snapshot, **options)


def _frame_identity(report):
    from .profile import FRAME_SCHEMA

    if not isinstance(report, dict) or report.get("schema") != FRAME_SCHEMA:
        raise ValueError("expected a live frame profile")
    identity = report.get("pid"), report.get("generation"), report.get("run")
    if any(type(n) is not int or n < 1 for n in identity):
        raise ValueError("invalid live frame identity")
    return identity


def _frame_metric(sort):
    from .profile import SORTS

    if not isinstance(sort, str) or sort not in SORTS or sort in ("peak", "live"):
        raise ValueError("rank by an additive frame metric")
    return SORTS[sort]


class NodeCosts:
    """Accumulate one additive cost per measured node in a single generation.

    Call record(vm.profile) once for each consecutive run of interest, then
    pass at() or operations() a hotspot from group="origin" for the same
    runs and metric. Use at() for IDs and operations() for grouped costs.
    Start a new collector after reload. No raw frame is retained.
    """

    def __init__(self, *, origins, sort=None):
        self._maps = _origin_maps(origins)
        if not self._maps:
            raise ValueError("node costs require origins")
        self._metric = _frame_metric(sort) if sort is not None else None
        self._identity = self._fields = None
        self._nodes, self._digests = {}, {}
        self._frames = self._names = 0

    def record(self, report):
        """Add a complete receipt. A refused frame leaves the collector intact."""
        pid, generation, run = _frame_identity(report)
        if self._frames >= _MAX_FRAMES:
            raise ValueError("node costs accept at most 120 frames")
        if self._identity is not None and (pid, generation, run - 1) != self._identity:
            raise ValueError("expected consecutive runs in one VM generation")
        if report.get("status") != "completed":
            raise ValueError("incomplete frame")
        try:
            # Reconcile all counters and reject truncated or unresolved captures,
            # even when only one operation will appear in the final ranking.
            totals = _collapse(report, {}).totals
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("invalid live frame profile") from exc
        fields = frozenset(totals)
        if self._fields is not None and self._fields != fields:
            raise ValueError("incompatible measurement modes in node costs")
        metric = self._metric or ("ns" if "ns" in totals else "instructions")
        if metric not in totals:
            raise ValueError(f"frames do not measure {metric}")

        selected, updates = {}, {}
        count, names = len(self._nodes), self._names
        for origin, site in _origin_sites(report, self._maps, selected):
            value = site[metric]
            if not value:
                continue
            op = site.get("op")
            if not isinstance(op, str) or not op:
                raise ValueError("missing graph operation")
            operator = site.get("operator") if op in ("binary", "unary") else None
            if operator is not None and not (
                    isinstance(operator, str) and operator or type(operator) is int and 0 <= operator <= 255):
                raise ValueError("invalid graph operator")
            key = origin, site["id"]
            previous = self._nodes.get(key)
            if previous is None:
                count += 1
                names += sum(len(part.encode()) for part in (*origin[:-1], op))
                if isinstance(operator, str):
                    names += len(operator.encode())
                if count > _MAX_SITES or names > _MAX_NAMES:
                    raise ValueError("node costs exceed the history limit")
            elif previous[:2] != (op, operator):
                raise ValueError("graph operation changed within a generation")
            updates[key] = op, operator, value + (previous[2] if previous else 0)

        digests = {name: bound.digest for name, bound in selected.items()}
        if any(self._digests.get(name, digest) != digest for name, digest in digests.items()):
            raise ValueError("graph digest changed within a generation")
        self._nodes.update(updates)
        self._digests.update(digests)
        self._identity = pid, generation, run
        self._fields, self._metric, self._names = fields, metric, names
        self._frames += 1

    def _line_costs(self, row, limit):
        if type(limit) is not int or not 1 <= limit <= 128:
            raise ValueError("limit must be an integer from 1 to 128")
        if not self._frames:
            raise ValueError("no completed frames")
        if not isinstance(row, Mapping) or type(row.get("line")) is not int:
            raise ValueError("expected a generator line hotspot")
        origin = tuple(row.get(k) for k in ("file", "function", "path", "helper", "line"))
        matches = [(cost, key, op, operator)
                   for (location, key), (op, operator, cost) in self._nodes.items() if location == origin]
        total = sum(item[0] for item in matches)
        if (not matches or type(row.get("total")) is not int or row["total"] != total
                or type(row.get("mean")) not in (int, float) or row["mean"] != total / self._frames):
            raise ValueError("hotspot does not match the measured node costs")
        return matches, total

    def at(self, row, *, limit=3):
        """Rank positive node costs at a measured generator line, including the omitted cost."""
        matches, total = self._line_costs(row, limit)
        matches.sort(key=lambda item: (-item[0], item[1]))
        nodes = []
        for cost, key, op, operator in matches[:limit]:
            node = dict(id=key, op=op, total=cost, mean=cost / self._frames)
            if operator is not None:
                node["operator"] = operator
            nodes.append(node)
        return dict(nodes=nodes, total=total, remainder=total - sum(n["total"] for n in nodes),
                    truncated=len(matches) > limit)

    def operations(self, row, *, limit=3):
        """Group every contributing node on a measured line by operation and operator."""
        matches, total = self._line_costs(row, limit)
        groups = {}
        for cost, _, op, operator in matches:
            amount, count = groups.get((op, operator), (0, 0))
            groups[op, operator] = amount + cost, count + 1

        def order(key):
            # Break ties by name, then missing, numeric and textual operators.
            op, operator = key
            return -groups[key][0], op, operator is not None, isinstance(operator, str), operator

        operations = []
        for op, operator in sorted(groups, key=order)[:limit]:
            cost, count = groups[op, operator]
            item = dict(op=op, nodes=count, total=cost, mean=cost / self._frames)
            if operator is not None:
                item["operator"] = operator
            operations.append(item)
        return dict(operations=operations, remainder=total - sum(item["total"] for item in operations))


class FrameWindow:
    """Retain compact summaries of up to 120 runs per generation, including the prior one.

    Feed saved, full frame profiles in VM order with record(). Or query a
    profiled LiveSession directly with vm.profile(frames=120, budget_ms=16.67).
    Query group="target" for measured calls by file, caller and target.
    For groups "origin" and "helper", pass origins={"scene.hvb": bound_map} or a tuple
    of maps per filename to cover several generated revisions.
    Use paired=True to compare the same run numbers across a reload and
    rank work added and saved per group before averaging can cancel it.
    Each window includes its own ranked hotspots. Their totals plus
    remainder (unlisted groups) and unattributed equal the exact total.
    Use end_run=N to end each selected window at a retained run, inclusive.
    Set frames=1 to inspect that run alone without advancing the VM.
    The caller is responsible for replaying equivalent inputs.
    Queries are passive and never rerun user code.
    """

    def __init__(self, *, origins=None):
        self._maps = _origin_maps(origins)
        self._pid = self._generation = None
        self._current, self._previous = _Frames(), _Frames()

    def record(self, report):
        pid, generation, run = _frame_identity(report)
        if self._pid is not None:
            if pid != self._pid or generation < self._generation:
                raise ValueError("unrelated or stale live frame")
            if generation == self._generation and run != self._current.samples[-1].run + 1:
                raise ValueError("expected consecutive live runs")
        if generation != self._generation:
            # An accepted image can be superseded without producing a frame.
            self._previous = self._current if self._generation == generation - 1 else _Frames()
            self._pid, self._generation, self._current = pid, generation, _Frames()
        try:
            if report.get("status") != "completed":
                raise ValueError("incomplete frame")
            sample = _collapse(report, self._maps)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            # Keep the original report readable for diagnosis, even if this
            # interval cannot participate in a complete multi-frame result.
            sample = _Sample(run, {}, {}, {}, 0, str(exc) or "invalid frame")
        self._current.add(sample)
        return _Completed(report, self)

    def _snapshot(self):
        return self._pid, self._generation, tuple(self._current.samples), tuple(self._previous.samples)

    def __call__(self, **options):
        return _report(*self._snapshot(), **options)


def _stats(values):
    ordered = sorted(values)
    n = len(ordered)
    return {"mean": sum(ordered) / n, "max": ordered[-1],
            **{f"p{p}": ordered[(p * n - 1) // 100] for p in (50, 95, 99)}}


def _costs(sample, group, metric):
    if group in ("origin", "helper"):
        if sample.origin_error:
            raise ValueError(f"cannot attribute run {sample.run}: {sample.origin_error}")
        if sample.origins is None:
            raise ValueError("supply origins when creating the live session or frame window")
        for key, row in sample.origins.items():
            yield (key if group == "origin" else key[:-1]), row[metric]
        return
    if group == "target":
        yield from sample.targets.items()
        return
    for (file, name), row in sample.groups.items():
        if file == "<vm>" or (group == "function" and name is None):
            continue
        key = (file, name) if group == "function" else (file,)
        yield key, row[metric]


def _aggregate(samples, generation, metric, group, budget):
    if not samples:
        raise ValueError("no completed frames")
    fields = samples[-1].totals.keys()
    costs, late = {}, {}
    other = late_other = misses = 0
    for sample in samples:
        if sample.error:
            raise ValueError(f"cannot summarize run {sample.run}: {sample.error}")
        if metric == "calls" and ("calls" not in sample.totals or "calls" not in fields):
            raise ValueError("record a new profile with measured call counts")
        if sample.totals.keys() != fields:
            raise ValueError("incompatible measurement modes in frame history")
        if metric not in sample.totals:
            raise ValueError(f"frames do not measure {metric}")
        if budget is not None and "elapsed_ns" not in sample.totals:
            raise ValueError("frame budgets require VM boundary measurements")
        missed = budget is not None and sample.totals["elapsed_ns"] > budget
        misses += missed
        unassigned = sample.totals[metric]
        for key, value in _costs(sample, group, metric):
            if not value:
                continue
            unassigned -= value
            costs[key] = costs.get(key, 0) + value
            if missed:
                late[key] = late.get(key, 0) + value
        other += unassigned
        if missed:
            late_other += unassigned
    info = {"generation": generation, "frames": len(samples), "first_run": samples[0].run,
            "last_run": samples[-1].run, "unattributed": other,
            "metrics": {k: _stats([s.totals[k] for s in samples]) for k in fields}}
    if "elapsed_ns" in fields:
        info["slowest_run"] = max(samples, key=lambda s: s.totals["elapsed_ns"]).run
    if budget is not None:
        info.update(missed=misses, missed_unattributed=late_other)
    return info, costs, late


def _paired_groups(previous, current, group, metric, limit, identity):
    """Separate increases and decreases before combining runs or limiting rows."""
    added, saved = {}, {}
    other = dict(added=0, saved=0)
    for old, new in zip(previous, current):
        # Several sites can resolve to the same file or helper. Combine them
        # within this pair first, so moved work inside a group cancels out.
        deltas = {}
        for sample, sign in ((old, -1), (new, 1)):
            for key, value in _costs(sample, group, metric):
                if value:
                    deltas[key] = deltas.get(key, 0) + sign * value
        remainder = new.totals[metric] - old.totals[metric] - sum(deltas.values())
        other["added" if remainder > 0 else "saved"] += abs(remainder)
        for key, delta in deltas.items():
            if not delta:
                continue
            direction = added if delta > 0 else saved
            amount = abs(delta)
            total, runs, peak, run = direction.get(key, (0, 0, 0, 0))
            if amount > peak:
                peak, run = amount, new.run
            direction[key] = total + amount, runs + 1, peak, run

    def rank(direction):
        total = sum(row[0] for row in direction.values())
        keys = sorted(direction, key=lambda k: (-direction[k][0], k))[:limit]
        rows = []
        for key in keys:
            amount, runs, peak, run = direction[key]
            rows.append({**identity(key), "total": amount, "runs": runs,
                         "max": peak, "max_run": run})
        return dict(total=total, groups=len(direction), hotspots=rows,
                    remainder=total - sum(row["total"] for row in rows))

    return dict(added=rank(added), saved=rank(saved), unattributed=other)


def _paired(previous, current, budget):
    """Compare each retained run with its counterpart in the preceding generation."""
    if [s.run for s in previous] != [s.run for s in current]:
        raise ValueError("paired windows require identical run numbers")
    metrics = {}
    for name in current[0].totals:
        # Subtract exact counters before taking means or nearest-rank percentiles.
        deltas = [new.totals[name] - old.totals[name] for old, new in zip(previous, current)]
        stats = _stats(deltas)
        stats.update(min=min(deltas), lower=sum(d < 0 for d in deltas),
                     higher=sum(d > 0 for d in deltas), equal=deltas.count(0))
        for extreme in ("min", "max"):
            stats[extreme + "_run"] = current[deltas.index(stats[extreme])].run
        metrics[name] = stats
    result = {"frames": len(current), "metrics": metrics}
    if budget is not None:
        counts = dict(met_both=0, missed_both=0, newly_missed=0, recovered=0)
        for old, new in zip(previous, current):
            late = new.totals["elapsed_ns"] > budget
            if old.totals["elapsed_ns"] > budget:
                key = "missed_both" if late else "recovered"
            else:
                key = "newly_missed" if late else "met_both"
            counts[key] += 1
        result["budget"] = counts
    return result


def _window(samples, generation, frames, end_run):
    if end_run is None:
        return samples[-frames:]
    # record() requires consecutive run numbers. Only a prefix can be evicted.
    if not samples[0].run <= end_run <= samples[-1].run:
        raise ValueError(f"run {end_run} is not retained in generation {generation} "
                         f"(available {samples[0].run}..{samples[-1].run})")
    stop = end_run - samples[0].run + 1
    return samples[max(0, stop - frames):stop]


def _report(pid, generation, current, previous, *, frames=120, group="function",
            budget_ms=None, sort=None, limit=10, compare=True, paired=False, end_run=None):
    if type(frames) is not int or not 1 <= frames <= _MAX_FRAMES:
        raise ValueError("frames must be an integer from 1 to 120")
    if end_run is not None and (type(end_run) is not int or end_run < 1):
        raise ValueError("end_run must be a positive integer")
    if type(limit) is not int or not 1 <= limit <= 128:
        raise ValueError("limit must be an integer from 1 to 128")
    if group not in ("function", "file", "target", "origin", "helper") or type(compare) is not bool:
        raise ValueError("use group='function', 'file', 'target', 'origin' or 'helper' and a boolean compare")
    if not current:
        raise ValueError("no completed frames")
    if type(paired) is not bool:
        raise ValueError("paired must be a boolean")
    if paired and (not compare or not previous):
        raise ValueError("paired windows require compare=True and a previous generation")
    current = _window(current, generation, frames, end_run)
    if compare and previous:
        previous = _window(previous, generation - 1, frames, end_run)
    if group == "target":
        if sort is not None and sort != "calls":
            raise ValueError("group='target' requires sort='calls'")
        sort = "calls"
    elif sort is None:
        sort = "time" if "ns" in current[-1].totals else "instructions"
    metric = _frame_metric(sort)
    budget = None
    if budget_ms is not None:
        if type(budget_ms) not in (float, int) or not 0.000001 <= budget_ms <= 1e12:
            raise ValueError("budget_ms must be finite and at least one nanosecond")
        budget = round(budget_ms * 1_000_000)

    def identity(key):
        if group in ("origin", "helper"):
            return dict(zip(("file", "function", "path", "helper", "line"), key))
        return dict(zip(("file", "function", "target"), key))

    def rank(totals, n):
        keys = sorted(totals, key=lambda k: (-totals[k], k))[:limit]
        return [{**identity(k), "total": totals[k], "mean": totals[k] / n} for k in keys]

    def window(samples, version):
        info, costs, late = _aggregate(samples, version, metric, group, budget)
        hotspots = rank(costs, info["frames"])
        # Derive the residual in integer space, never from the rounded mean.
        total = sum(sample.totals[metric] for sample in samples)
        info.update(total=total, hotspots=hotspots, groups=len(costs), truncated=len(costs) > limit,
                    remainder=total - info["unattributed"] - sum(row["total"] for row in hotspots))
        if budget is not None:
            missed = rank(late, info["missed"])
            assigned = sum(late.values())
            info.update(budget_ns=budget, missed_hotspots=missed, missed_groups=len(late),
                        missed_total=assigned + info["missed_unattributed"],
                        missed_remainder=assigned - sum(row["total"] for row in missed))
        return info, costs

    info, costs = window(current, generation)
    result = {"schema": "nil.frame-window.v1", "pid": pid, **info, "group": group, "metric": metric}
    if compare and previous:
        before, prior = window(previous, generation - 1)
        if before["metrics"].keys() != info["metrics"].keys():
            raise ValueError("incompatible measurement modes across revisions")
        if paired:
            result["paired"] = _paired(previous, current, budget)
            result["paired"]["groups"] = _paired_groups(
                previous, current, group, metric, limit, identity)
        # Subtract in integer space so large counters that differ by one
        # remain distinguishable even if their displayed means round alike.
        old_n, new_n = len(previous), len(current)
        def difference(a, b):
            return (b * old_n - a * new_n) / (old_n * new_n)

        deltas = {}
        for key in prior.keys() | costs.keys():
            a, b = prior.get(key, 0), costs.get(key, 0)
            delta = difference(a, b)
            if delta:
                deltas[key] = {**identity(key), "before": a / old_n, "after": b / new_n,
                               "delta": delta}
        keys = sorted(deltas, key=lambda k: (-abs(deltas[k]["delta"]), k))[:limit]
        result.update(previous=before, changes=[deltas[k] for k in keys], changed_groups=len(deltas),
                      mean_delta={k: difference(sum(s.totals[k] for s in previous),
                                                sum(s.totals[k] for s in current))
                                  for k in info["metrics"]})
    return result
