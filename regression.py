"""Compare graph and source-line stops across SDK builds, independent of VM addresses."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re

from . import _rerun
from ._rerun import MAX_PROBE_LIMIT, MAX_STDOUT

SCHEMA = "nil.probes.v1"
LINE_SCHEMA = "nil.lines.v1"
TRACE_SCHEMA = "nil.trace.v1"
MAX_FRAMES = 120
MAX_SITES = 16384
MAX_REPORT_BYTES = 64 * 1024 * 1024


class ProbeMismatch(ValueError):
    """First differing field and optional site, without printing observed values."""

    def __init__(self, generation, field, site=None, *, local=None, frame=None, hit=None):
        self.generation, self.field, self.site, self.local = generation, field, site, local
        self.frame, self.hit = frame, hit
        where = f" at {site}" if site is not None else ""
        if frame is not None:
            where += f" in frame {frame}"
        if hit is not None:
            where += f", hit {hit}"
        if local is not None:
            where += f" (local {local})"
        super().__init__(f"Generation {generation} differs in {field}{where}")


def _json(value):
    # Ordinary mapping equality conflates Boolean, integer and float values.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _key(site):
    return f"{site['file']}/{site['function']}/{site['id']}"


def _check_hit(hit, site, key, require_all):
    if (not isinstance(hit, dict) or hit.get("event") != "probe"
            or type(hit.get("root")) is not int or type(hit.get("line")) is not int
            or (hit.get("function"), hit["root"], hit["line"]) !=
               (site["function"], site["id"], site["line"])):
        raise RuntimeError(f"Missing or misplaced graph probe at {key}")
    if hit.get("truncated") is not False:
        raise RuntimeError(f"Truncated slice at {key}. Increase the probe limit up to 128")
    if hit.get("locals_truncated"):
        raise RuntimeError(f"Truncated debugger locals at {key}")
    nodes, edges, values = hit.get("nodes"), hit.get("edges"), hit.get("values")
    if (not isinstance(nodes, list) or not 1 <= len(nodes) <= MAX_PROBE_LIMIT
            or not isinstance(edges, list) or len(edges) > MAX_PROBE_LIMIT
            or not isinstance(values, dict) or hit.get("direction") != "up"
            or not all(isinstance(n, list) and len(n) >= 2 and type(n[0]) is int
                       and n[0] > 0 and isinstance(n[1], str) for n in nodes)
            or nodes[0][:2] != [site["id"], site["op"]]):
        raise RuntimeError(f"Invalid graph slice at {key}")
    ids = {n[0] for n in nodes}
    if len(ids) != len(nodes) or not all(
            isinstance(e, list) and len(e) == 3 and type(e[0]) is int and e[0] in ids
            and type(e[1]) is int and e[1] in ids and type(e[2]) in (int, str) for e in edges):
        raise RuntimeError(f"Invalid graph edges at {key}")
    # A probe stops before its root executes. Untaken arms and scoped values
    # can be absent even when the graph itself is complete.
    producers = {str(node[0]) for node in nodes[1:]}
    if not values.keys() <= producers or (require_all and values.keys() != producers):
        raise RuntimeError(f"Incomplete or unexpected upstream values at {key}")


def _text_file(name):
    return (not name.startswith("nilstd/") and
            name.lower().endswith((".ny", ".matrix", ".mat")))


def _line_key(name, line):
    if (not isinstance(name, str) or "\0" in name or os.path.isabs(name)
            or os.path.normpath(name) != name or not _text_file(name)
            or type(line) is not int or not 1 <= line <= 0x7fffffff):
        raise ValueError("Expected an entry-relative Ny or Matrix file and a positive line number")
    return f"{name}:{line}"


def _selection(lines, max_sites):
    if lines is None:
        return None
    keys = set()
    for item in lines:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("Each line selector must be a (file, line) pair")
        name, number = item
        key = _line_key(os.path.normpath(os.fspath(name)), number)
        if key in keys:
            raise ValueError(f"Duplicate line selection {key}")
        keys.add(key)
        if len(keys) > max_sites:
            raise ValueError(f"Too many selected lines for max_sites={max_sites}")
    if not keys:
        raise ValueError("Select at least one source line")
    return sorted(keys)


def _check_line(hit, key, line):
    if (not isinstance(hit, dict) or hit.get("event") != "probe" or
            type(hit.get("line")) is not int or hit["line"] != line or
            not isinstance(hit.get("locals"), dict) or len(hit["locals"]) > 128 or
            not all(isinstance(k, str) and len(k.encode()) <= 128 for k in hit["locals"])):
        raise RuntimeError(f"Missing or misplaced line probe at {key}")
    if hit.get("truncated") or hit.get("locals_truncated"):
        raise RuntimeError(f"Truncated debugger locals at {key}")


def _state(vm, checkpoint, timeout):
    if checkpoint is None:
        return {}

    def encode(value):
        return value.hex() if isinstance(value, bytes) else value

    slots = vm.inspect_state(*checkpoint.names, timeout=timeout)
    return {name: dict(type=slots[name]["type"], before=encode(checkpoint[name]),
                       after=encode(slots[name]["value"])) for name in checkpoint.names}


def _output(frame):
    try:
        return {"stdout": frame["stdout"].decode("utf-8")}
    except UnicodeDecodeError:
        return {"stdout_hex": frame["stdout"].hex()}


def _frame(vm, checkpoint, timeout, **location):
    options = dict(timeout=timeout, **location)
    frame = vm.rerun(**options) if checkpoint is None else vm.replay(checkpoint, **options)
    if frame.get("stdout_truncated") is not False or "stdout_from" in frame:
        raise RuntimeError("Expected complete stdout from exactly one live run")
    profile = vm.profile
    if (not profile or profile["status"] != "completed" or profile["truncated"]
            or profile["unresolved_graphs"] or profile["site_count"] != len(profile["sites"])):
        raise RuntimeError("Incomplete execution profile")
    return frame, profile


def _inventory(profile, root, function, line_mode, selection):
    # Use the launcher's checked entry directory even when Djinn resolved
    # a nested project entry. Never rebind a path supplied by a reference.
    files, costs, sites, paths, digests = {}, {}, {}, {}, {}
    requested = set(selection or ())
    for row in profile["sites"]:
        raw = row["file"]
        name = os.path.relpath(raw, root) if os.path.isabs(raw) else raw
        if files.setdefault(name, raw) != raw:
            raise RuntimeError(f"Ambiguous profile file {name}")
        costs[name] = costs.get(name, 0) + row["instructions"]
        if line_mode:
            if not _text_file(name) or not row["line"]:
                continue
            key = _line_key(name, row["line"])
            if requested and key not in requested:
                continue
            if key in sites:
                raise RuntimeError(f"Ambiguous source line {key}")
            sites[key] = {"line": row["line"]}
            paths[key] = root / raw
            continue
        if row["id"] is None or (function is not None and row["function"] != function):
            continue
        digest = profile.get("graph_digests", {}).get(raw)
        if not digest:
            raise RuntimeError(f"Missing or ambiguous graph digest for {name}")
        digests[name] = digest
        site = {k: v for k, v in row.items() if k not in ("instructions", "ns")}
        site["file"] = name
        key = _key(site)
        if key in sites:
            raise RuntimeError(f"Duplicate graph site {key}")
        sites[key] = site
        paths[key] = root / raw
    if sum(costs.values()) != profile["totals"]["instructions"]:
        raise RuntimeError("Profile sites do not account for the measured instructions")
    missing = requested - sites.keys()
    if missing:
        raise RuntimeError(f"Source line was not executed: {min(missing)}")
    if line_mode and not sites:
        raise RuntimeError("No executed Ny or Matrix source lines in this run")
    if not sites:
        scope = f" in function {function}" if function else ""
        raise RuntimeError(f"No executed Hivemind graph sites{scope} in this run. Try --lines for Ny or Matrix")
    return costs, sites, paths, digests


def _execution(profile):
    # A different branch can print the same bytes. Compare execution counts
    # within one capture, but allow different builds to issue different code.
    return {(row["file"], row["line"]): row["instructions"] for row in profile["sites"]}


def capture_probes(vm, checkpoint=None, *, function=None, max_sites=128, require_all=False, timeout=30):
    """Replay one unprobed run and one run per executed site in a parked LiveSession.

    Pass live.vm for a LiveBuffer. Enable profile and stdout_limit at startup.
    Only checkpointed globals are reset. Omit the checkpoint for repeatable
    stateless code. Guest effects repeat. The last probe stays selected.
    Set function to restrict the replay to an exact function name. The
    timeout applies to each run. The returned JSON-ready report includes
    output and visible values, which may be sensitive.
    """
    if function is not None and (not isinstance(function, str) or not function):
        raise ValueError("function must be a nonempty name")
    if type(require_all) is not bool:
        raise TypeError("require_all must be a boolean")
    return _capture(vm, checkpoint, max_sites, timeout, function=function, require_all=require_all)


def capture_lines(vm, checkpoint=None, *, lines=None, max_sites=128, timeout=30):
    """Compare first-hit local previews at executed Ny and Matrix source lines.

    Pass (entry-relative file, one-based line) pairs to select exact stops,
    or omit lines for every executed project line. As with capture_probes,
    effects repeat and only the selected checkpoint globals are restored.
    Reports include those globals before and after the run, stdout and locals.
    """
    return _capture(vm, checkpoint, max_sites, timeout, line_mode=True, lines=lines)


def _capture(vm, checkpoint, max_sites, timeout, *, function=None, require_all=False,
             line_mode=False, lines=None):
    if type(max_sites) is not int or not 1 <= max_sites <= MAX_SITES:
        raise ValueError(f"max_sites must be an integer from 1 to {MAX_SITES}")
    selection = _selection(lines, max_sites)
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    vm._require_boundary()
    if not vm._profiling or vm._stdout_limit is None:
        raise ValueError("Enable profile and stdout_limit when opening the live session")
    if not vm._profile_root:
        raise RuntimeError("Probe replay requires a matching SDK host with profile locations")
    frame, profile = _frame(vm, checkpoint, timeout, probe=None)
    costs, sites, paths, digests = _inventory(profile, Path(vm._profile_root), function, line_mode, selection)
    execution = _execution(profile)
    if len(sites) > max_sites:
        raise ValueError(f"Found {len(sites)} probe sites, exceeding max_sites={max_sites}")
    probes = {}
    report = dict(schema=LINE_SCHEMA if line_mode else SCHEMA, generation=frame["generation"],
                  exit_code=profile["exit_code"], instructions=costs)
    if line_mode:
        report.update(selection=selection, state=_state(vm, checkpoint, timeout))
        baseline_state = _json(report["state"])
    else:
        report.update(graph_digests=digests, sites=sites)
    report["matching_probes"] = probes
    if function is not None:
        report["function"] = function
    report.update(_output(frame))
    size = len(_json(report))
    for key, site in sites.items():
        path = paths[key]
        target = dict(line=site["line"]) if line_mode else dict(probe=(site["function"], site["id"]))
        result, observed = _frame(vm, checkpoint, timeout, source=path, **target)
        if (result["generation"] != frame["generation"] or result["stdout"] != frame["stdout"]
                or observed["exit_code"] != report["exit_code"]
                or observed.get("graph_digests") != profile.get("graph_digests")
                or _execution(observed) != execution
                or (line_mode and baseline_state != _json(_state(vm, checkpoint, timeout)))):
            raise RuntimeError(f"Replay changed the observed run at {key}. Check the checkpoint inputs")
        hit = vm.probe
        if line_mode:
            _check_line(hit, key, site["line"])
        else:
            _check_hit(hit, site, key, require_all)
        if (hit["source"] != str(path) or hit["generation"] != report["generation"]
                or hit["run"] != result["run"] or hit["pid"] != result["pid"]):
            raise RuntimeError(f"Unexpected probe revision, run or source at {key}")
        probe = {k: v for k, v in hit.items() if k not in ("pid", "pc", "source", "run", "hit")}
        size += len(_json(key)) + len(_json(probe)) + 2
        if size > MAX_REPORT_BYTES:
            raise ValueError("Probe report exceeds 64 MiB")
        probes[key] = probe
    return report


def _trace_target(source, line, probe):
    name = os.path.normpath(os.fspath(source))
    if (not isinstance(name, str) or os.path.isabs(name) or "\0" in name
            or len(os.fsencode(name)) > 16384):
        raise ValueError("Expected an entry-relative trace source")
    if (line is None) == (probe is None):
        raise ValueError("Select one source line or graph node for a trace")
    if line is not None:
        _line_key(name, line)
        return dict(file=name, line=line)
    if (not name.lower().endswith(".hvb") or not isinstance(probe, (list, tuple))
            or len(probe) != 2 or not isinstance(probe[0], str) or not probe[0]
            or "\0" in probe[0] or len(probe[0].encode()) > 1024
            or type(probe[1]) is not int or not 1 <= probe[1] <= 0x7fffffff):
        raise ValueError("Expected an .hvb file, graph function and positive node ID")
    return dict(file=name, function=probe[0], id=probe[1])


def _trace_key(target):
    return _line_key(target["file"], target["line"]) if "line" in target else _key(target)


def _trace_shape(hit, target, key):
    nodes = hit.get("nodes")
    if (not isinstance(nodes, list) or not nodes or not isinstance(nodes[0], list)
            or len(nodes[0]) < 2 or type(hit.get("line")) is not int or hit["line"] < 1):
        raise ValueError(f"Invalid graph trace at {key}")
    site = dict(target, op=nodes[0][1], line=hit["line"])
    _check_hit(hit, site, key, False)
    return {k: hit[k] for k in ("nodes", "edges", "line", "root", "direction", "function", "truncated")}


def _trace_setup(vm, target, frames, timeout):
    if type(frames) is not int or not 1 <= frames <= MAX_FRAMES:
        raise ValueError(f"frames must be an integer from 1 to {MAX_FRAMES}")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    vm._require_boundary()
    if not vm._profiling or vm._stdout_limit is None or not vm._profile_root:
        raise ValueError("Enable profile and stdout_limit for a trace")
    path = Path(os.path.abspath(Path(vm._profile_root) / target["file"]))
    if "line" in target:
        return dict(source=path, line=target["line"])
    return dict(source=path, probe=(target["function"], target["id"]))


def capture_trace(vm, checkpoint=None, *, source, line=None, probe=None, frames=1, timeout=30):
    """Advance a parked session by exactly frames runs, retaining one site's ordered hits.

    Open with profile, stdout_limit and probe_hits of 2..128. Specify an
    entry-relative source and either line=N or probe=(function, node).
    Restore a checkpoint only on the first frame. Later frames continue
    from the previous frame's state. External effects repeat.
    """
    target = _trace_target(source, line, probe)
    location = _trace_setup(vm, target, frames, timeout)
    if vm.probe_hits < 2:
        raise ValueError("Enable probe_hits of at least two for a trace")
    path = location["source"]
    key = _trace_key(target)
    rows = []
    start = vm.run
    report = dict(schema=TRACE_SCHEMA, generation=vm.generation, target=target,
                  hit_limit=vm.probe_hits, frames=rows)
    size = len(_json(report)) + 1
    for index in range(1, frames + 1):
        # No discovery pass. A cooperative VM can use its run number as a clock.
        frame, profile = _frame(vm, checkpoint if index == 1 else None, timeout, **location)
        location = {}  # Keep the bound probe without reloading the source.
        if frame["generation"] != report["generation"] or frame["run"] != start + index:
            raise RuntimeError(f"Live revision or run changed during frame {index}")
        state = _state(vm, checkpoint, timeout)
        if rows:
            for name, slot in state.items():
                slot["before"] = rows[-1]["state"][name]["after"]
        hits = []
        row = dict(probe_count=frame["probe_count"], hits=hits, state=state,
                   instructions=profile["totals"]["instructions"],
                   exit_code=profile["exit_code"], **_output(frame))
        for hit in vm.probes:
            if (hit.get("source") != str(path) or
                    any(hit.get(k) != frame[k] for k in ("pid", "run", "generation"))):
                raise RuntimeError(f"Unexpected trace revision, run or source at {key}")
            if line is not None:
                _check_line(hit, key, line)
                hits.append({"locals": hit["locals"]})
            else:
                shape = _trace_shape(hit, target, key)
                if "graph" not in report:
                    report["graph"] = shape
                    size += len(_json(shape)) + len(',"graph":')
                elif report["graph"] != shape:
                    raise RuntimeError(f"Graph slice changed during trace at {key}")
                hits.append({"values": hit["values"]})
        size += len(_json(row)) + bool(rows)
        if size > MAX_REPORT_BYTES:
            raise ValueError("Probe report exceeds 64 MiB")
        rows.append(row)
    if not any(row["probe_count"] for row in rows):
        raise RuntimeError(f"No visits to {key} in {frames} frame(s)")
    return report


def _scalar(kind, value):
    if kind == "text":
        return (isinstance(value, str) and len(value) <= MAX_STDOUT * 2
                and re.fullmatch(r"(?:[0-9a-f]{2})*", value) is not None)
    if kind == "bool":
        return type(value) is bool
    if kind == "f64":
        return type(value) is float and math.isfinite(value)
    bounds = {"i32": (-2**31, 2**31), "i64": (-2**63, 2**63), "u8": (0, 256)}
    return (type(value) is int and kind in bounds
            and bounds[kind][0] <= value < bounds[kind][1])


def _validate_lines(report):
    probes = report["matching_probes"]
    if ("selection" not in report or "function" in report or len(probes) > MAX_SITES
            or (report["selection"] is not None and report["selection"] != sorted(probes))):
        raise ValueError("Invalid line selection or incomplete line coverage")
    for key, hit in probes.items():
        if not isinstance(key, str) or not isinstance(hit, dict):
            raise ValueError("Invalid source line record")
        file = key.rpartition(":")[0]
        if (_line_key(file, hit.get("line")) != key or file not in report["instructions"]
                or type(hit.get("generation")) is not int or hit["generation"] != report["generation"]):
            raise ValueError(f"Inconsistent line probe at {key}")
        try:
            _check_line(hit, key, hit["line"])
        except RuntimeError as error:
            raise ValueError(str(error)) from error
    _validate_state(report.get("state"))


def _validate_state(state):
    if not isinstance(state, dict):
        raise ValueError("Missing checkpoint state in reference")
    if state:
        _rerun.inspect(0, 0, state)
    for name, slot in state.items():
        if (not isinstance(slot, dict) or not isinstance(slot.get("type"), str)
                or not all(_scalar(slot["type"], slot.get(k)) for k in ("before", "after"))):
            raise ValueError(f"Invalid checkpoint values for {name}")


def _validate_output(report):
    if type(report.get("exit_code")) is not int:
        raise ValueError("Invalid probe exit code")
    if ("stdout" in report) == ("stdout_hex" in report):
        raise ValueError("Expected exactly one probe output representation")
    if "stdout" in report:
        if not isinstance(report["stdout"], str) or len(report["stdout"].encode()) > MAX_STDOUT:
            raise ValueError("Invalid probe stdout")
    elif (not isinstance(report["stdout_hex"], str) or len(report["stdout_hex"]) > MAX_STDOUT * 2
          or not re.fullmatch(r"(?:[0-9a-f]{2})*", report["stdout_hex"])):
        raise ValueError("Invalid probe output bytes")


def _validate_trace(report):
    target, limit, rows = report.get("target"), report.get("hit_limit"), report.get("frames")
    if (not isinstance(target, dict) or not isinstance(target.get("file"), str)
            or type(limit) is not int or not 2 <= limit <= _rerun.MAX_PROBE_HITS
            or not isinstance(rows, list) or not 1 <= len(rows) <= MAX_FRAMES):
        raise ValueError("Invalid trace target, hit limit or frame count")
    line = target.get("line")
    probe = None if line is not None else (target.get("function"), target.get("id"))
    if _trace_target(target["file"], line, probe) != target:
        raise ValueError("Invalid trace target")
    key = _trace_key(target)
    if line is None:
        graph = report.get("graph")
        if not isinstance(graph, dict):
            raise ValueError("Missing graph slice in trace")
        try:
            shape = _trace_shape(dict(graph, event="probe", values={}), target, key)
        except RuntimeError as error:
            raise ValueError(str(error)) from error
        if shape != graph:
            raise ValueError("Invalid trace graph metadata")
        producers = {str(n[0]) for n in shape["nodes"][1:]}
    elif "graph" in report:
        raise ValueError("Unexpected graph in line trace")
    previous = None
    for index, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or type(row.get("probe_count")) is not int
                or not 0 <= row["probe_count"] < 1 << 63 or not isinstance(row.get("hits"), list)
                or len(row["hits"]) != min(row["probe_count"], limit)
                or type(row.get("instructions")) is not int or row["instructions"] < 0):
            raise ValueError(f"Invalid hit coverage or counters in frame {index}")
        _validate_output(row)
        _validate_state(row.get("state"))
        state = row["state"]
        if previous is not None and (state.keys() != previous.keys() or any(
                slot["type"] != previous[name]["type"] or
                _json(slot["before"]) != _json(previous[name]["after"]) for name, slot in state.items())):
            raise ValueError(f"Discontinuous checkpoint state in frame {index}")
        previous = state
        for hit in row["hits"]:
            field = "locals" if line is not None else "values"
            if not isinstance(hit, dict) or set(hit) != {field} or not isinstance(hit[field], dict):
                raise ValueError(f"Invalid observation in frame {index}")
            if line is None:
                if not hit[field].keys() <= producers:
                    raise ValueError(f"Unexpected graph inputs in frame {index}")
            else:
                try:
                    _check_line(dict(hit, event="probe", line=line), key, line)
                except RuntimeError as error:
                    raise ValueError(str(error)) from error
    if not any(row["probe_count"] for row in rows):
        raise ValueError("Trace contains no observations")


def _difference(left, right):
    for name in sorted(left.keys() | right.keys()):
        if name not in left or name not in right or _json(left[name]) != _json(right[name]):
            return name
    return None


def _compare_trace(actual, expected):
    generation = actual["generation"]
    key = _trace_key(actual["target"])
    for name in ("target", "hit_limit"):
        if actual[name] != expected[name]:
            raise ProbeMismatch(generation, name, key)
    if len(actual["frames"]) != len(expected["frames"]):
        raise ProbeMismatch(generation, "frames", key)
    field = "locals" if "line" in actual["target"] else "values"
    for index, (left, right) in enumerate(zip(actual["frames"], expected["frames"]), 1):
        for ordinal, (a, b) in enumerate(zip(left["hits"], right["hits"]), 1):
            name = _difference(a[field], b[field])
            if name is not None:
                raise ProbeMismatch(generation, field, key, frame=index, hit=ordinal, local=name)
        for name in ("probe_count", "exit_code", "stdout", "stdout_hex"):
            if left.get(name) != right.get(name):
                raise ProbeMismatch(generation, name, key, frame=index)
        slot = _difference(left["state"], right["state"])
        if slot is not None:
            raise ProbeMismatch(generation, "state", slot, frame=index)
    if _json(actual.get("graph")) != _json(expected.get("graph")):
        raise ProbeMismatch(generation, "graph", key)


def validate_probes(report):
    """Check a detailed reference before executing any guest code."""
    if not isinstance(report, dict) or report.get("schema") not in (SCHEMA, LINE_SCHEMA, TRACE_SCHEMA):
        raise ValueError("Expected a detailed probe reference saved with --save or --details")
    generation = report.get("generation")
    if type(generation) is not int or generation < 1:
        raise ValueError("Invalid probe generation")
    if report["schema"] == TRACE_SCHEMA:
        return _validate_trace(report)
    if "function" in report and (not isinstance(report["function"], str) or not report["function"]):
        raise ValueError("Invalid probe function selector")
    _validate_output(report)
    graph_fields = ("sites", "graph_digests") if report["schema"] == SCHEMA else ()
    for field in ("matching_probes", "instructions", *graph_fields):
        if not isinstance(report.get(field), dict) or not report[field]:
            raise ValueError(f"Missing or invalid {field} in probe reference")
    if any(type(v) is not int or v < 0 for v in report["instructions"].values()):
        raise ValueError("Invalid probe instruction totals")
    if report["schema"] == LINE_SCHEMA:
        return _validate_lines(report)
    sites, probes = report["sites"], report["matching_probes"]
    if len(sites) > MAX_SITES or sites.keys() != probes.keys():
        raise ValueError("Incomplete graph site coverage in probe reference")
    for key, site in sites.items():
        if (not isinstance(site, dict) or not all(isinstance(site.get(k), str) and site[k]
                for k in ("file", "function", "op")) or type(site.get("line")) is not int
                or site["line"] <= 0 or type(site.get("id")) is not int or _key(site) != key
                or site["function"] != report.get("function", site["function"])):
            raise ValueError(f"Invalid probe site {key}")
        digest = report["graph_digests"].get(site["file"])
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid graph digest at {key}")
        try:
            _check_hit(probes[key], site, key, False)
        except RuntimeError as error:
            raise ValueError(str(error)) from error
        if type(probes[key].get("generation")) is not int or probes[key]["generation"] != generation:
            raise ValueError(f"Inconsistent probe generation at {key}")


def compare_probes(actual, expected):
    """Raise ProbeMismatch at the first semantic difference, ignoring work and timing."""
    validate_probes(actual)
    validate_probes(expected)
    generation = actual["generation"]
    if actual["schema"] != expected["schema"]:
        raise ProbeMismatch(generation, "schema")
    if actual["schema"] == TRACE_SCHEMA:
        return _compare_trace(actual, expected)
    for field in ("function", "selection", "exit_code", "stdout", "stdout_hex"):
        if actual.get(field) != expected.get(field):
            raise ProbeMismatch(generation, field)
    fields = (("state", "matching_probes") if actual["schema"] == LINE_SCHEMA else
              ("sites", "matching_probes", "graph_digests"))
    for field in fields:
        left, right = actual[field], expected[field]
        for key in sorted(left.keys() | right.keys()):
            if key not in left or key not in right:
                raise ProbeMismatch(generation, field, key)
            a, b = left[key], right[key]
            if field == "matching_probes":
                a = {k: v for k, v in a.items() if k != "generation"}
                b = {k: v for k, v in b.items() if k != "generation"}
            if _json(a) != _json(b):
                if field == "matching_probes" and actual["schema"] == LINE_SCHEMA:
                    name = _difference(a["locals"], b["locals"])
                    if name is not None:
                        raise ProbeMismatch(generation, field, key, local=name)
                raise ProbeMismatch(generation, field, key)
