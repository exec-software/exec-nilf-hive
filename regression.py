"""Compare observable graph stops across SDK builds, independent of VM addresses."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re

from ._rerun import MAX_PROBE_LIMIT, MAX_STDOUT

SCHEMA = "nil.probes.v1"
MAX_SITES = 16384
MAX_REPORT_BYTES = 64 * 1024 * 1024


class ProbeMismatch(ValueError):
    """First differing field and optional site, without printing observed values."""

    def __init__(self, generation, field, site=None):
        self.generation, self.field, self.site = generation, field, site
        where = f" at {site}" if site is not None else ""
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


def _frame(vm, checkpoint, timeout, *, path=None, target=None):
    options = dict(source=path, probe=target, timeout=timeout)
    frame = vm.rerun(**options) if checkpoint is None else vm.replay(checkpoint, **options)
    if frame.get("stdout_truncated") is not False or "stdout_from" in frame:
        raise RuntimeError("Expected complete stdout from exactly one live run")
    profile = vm.profile
    if (not profile or profile["status"] != "completed" or profile["truncated"]
            or profile["unresolved_graphs"] or profile["site_count"] != len(profile["sites"])):
        raise RuntimeError("Incomplete graph profile")
    return frame, profile


def _inventory(profile, root, function):
    # Use the launcher's checked entry directory even when Djinn resolved
    # a nested project entry. Never rebind a path supplied by a reference.
    files, costs, sites, paths, digests = {}, {}, {}, {}, {}
    for row in profile["sites"]:
        raw = row["file"]
        name = os.path.relpath(raw, root) if os.path.isabs(raw) else raw
        if files.setdefault(name, raw) != raw:
            raise RuntimeError(f"Ambiguous profile file {name}")
        costs[name] = costs.get(name, 0) + row["instructions"]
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
    if not sites:
        scope = f" in function {function}" if function else ""
        raise RuntimeError(f"No executed Hivemind graph sites{scope} in this run")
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
    if type(max_sites) is not int or not 1 <= max_sites <= MAX_SITES:
        raise ValueError(f"max_sites must be an integer from 1 to {MAX_SITES}")
    if type(require_all) is not bool:
        raise TypeError("require_all must be a boolean")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    vm._require_boundary()
    if not vm._profiling or vm._stdout_limit is None:
        raise ValueError("Enable profile and stdout_limit when opening the live session")
    if not vm._profile_root:
        raise RuntimeError("Probe replay requires a matching SDK host with profile locations")
    frame, profile = _frame(vm, checkpoint, timeout)
    costs, sites, paths, digests = _inventory(profile, Path(vm._profile_root), function)
    execution = _execution(profile)
    if len(sites) > max_sites:
        raise ValueError(f"Found {len(sites)} graph sites, exceeding max_sites={max_sites}")
    probes = {}
    report = dict(schema=SCHEMA, generation=frame["generation"], exit_code=profile["exit_code"],
                  instructions=costs, graph_digests=digests, sites=sites, matching_probes=probes)
    if function is not None:
        report["function"] = function
    try:
        report["stdout"] = frame["stdout"].decode("utf-8")
    except UnicodeDecodeError:
        report["stdout_hex"] = frame["stdout"].hex()
    size = len(_json(report))
    for key, site in sites.items():
        path = paths[key]
        result, observed = _frame(vm, checkpoint, timeout, path=path,
                                  target=(site["function"], site["id"]))
        if (result["generation"] != frame["generation"] or result["stdout"] != frame["stdout"]
                or observed["exit_code"] != report["exit_code"]
                or observed.get("graph_digests") != profile.get("graph_digests")
                or _execution(observed) != execution):
            raise RuntimeError(f"Replay changed the observed run at {key}. Check the checkpoint inputs")
        hit = vm.probe
        _check_hit(hit, site, key, require_all)
        if hit["source"] != str(path) or hit["generation"] != report["generation"]:
            raise RuntimeError(f"Unexpected graph revision or source at {key}")
        probe = {k: v for k, v in hit.items() if k not in ("pid", "pc", "source", "run")}
        size += len(_json(key)) + len(_json(probe)) + 2
        if size > MAX_REPORT_BYTES:
            raise ValueError("Probe report exceeds 64 MiB")
        probes[key] = probe
    return report


def validate_probes(report):
    """Check a detailed reference before executing any guest code."""
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        raise ValueError(f"Expected a {SCHEMA} reference saved with --details")
    generation = report.get("generation")
    if type(generation) is not int or generation < 1 or type(report.get("exit_code")) is not int:
        raise ValueError("Invalid probe generation or exit code")
    if "function" in report and (not isinstance(report["function"], str) or not report["function"]):
        raise ValueError("Invalid probe function selector")
    if ("stdout" in report) == ("stdout_hex" in report):
        raise ValueError("Expected exactly one probe output representation")
    if "stdout" in report:
        if not isinstance(report["stdout"], str) or len(report["stdout"].encode()) > MAX_STDOUT:
            raise ValueError("Invalid probe stdout")
    elif (not isinstance(report["stdout_hex"], str) or len(report["stdout_hex"]) > MAX_STDOUT * 2
          or not re.fullmatch(r"(?:[0-9a-f]{2})*", report["stdout_hex"])):
        raise ValueError("Invalid probe output bytes")
    for field in ("sites", "matching_probes", "graph_digests", "instructions"):
        if not isinstance(report.get(field), dict) or not report[field]:
            raise ValueError(f"Missing or invalid {field} in probe reference")
    sites, probes = report["sites"], report["matching_probes"]
    if len(sites) > MAX_SITES or sites.keys() != probes.keys():
        raise ValueError("Incomplete graph site coverage in probe reference")
    if any(type(v) is not int or v < 0 for v in report["instructions"].values()):
        raise ValueError("Invalid probe instruction totals")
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
    for field in ("function", "exit_code", "stdout", "stdout_hex"):
        if actual.get(field) != expected.get(field):
            raise ProbeMismatch(generation, field)
    for field in ("sites", "matching_probes", "graph_digests"):
        left, right = actual[field], expected[field]
        for key in sorted(left.keys() | right.keys()):
            if key not in left or key not in right:
                raise ProbeMismatch(generation, field, key)
            a, b = left[key], right[key]
            if field == "matching_probes":
                a = {k: v for k, v in a.items() if k != "generation"}
                b = {k: v for k, v in b.items() if k != "generation"}
            if _json(a) != _json(b):
                raise ProbeMismatch(generation, field, key)
