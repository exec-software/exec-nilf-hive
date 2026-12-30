"""Replay Hivemind graph sites or Ny and Matrix source lines and compare debugger observations."""

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys

from . import _rerun
from .profile import _save
from .regression import (LINE_SCHEMA, TRACE_SCHEMA, MAX_FRAMES, MAX_REPORT_BYTES, MAX_SITES,
                         ProbeMismatch, _selection, _trace_target, capture_lines, capture_probes,
                         capture_trace, compare_probes, validate_probes)
from .session import MAX_CALLER_DEPTH, MAX_RETURN_DEPTH, LiveSession
from .visits import (CALCULATED_SCHEMAS, EXPLAINED_SCHEMAS, MAX_DIFFERENCES, RETURN_SCHEMAS, VISIT_SCHEMAS,
                     capture_visits, compare_visits, validate_visits)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, json.dumps({"error": message}) + "\n")


def _line(text):
    name, _, number = text.rpartition(":")
    if not name or not number.isascii() or not number.isdecimal():
        raise argparse.ArgumentTypeError("expected FILE:N with a positive line number")
    return name, int(number)


def _reference(path):
    def unique(pairs):
        row = dict(pairs)
        if len(row) != len(pairs):
            raise ValueError("duplicate key in probe reference")
        return row

    def check(value, depth=0):
        # Check the whole document before launch, including values the
        # comparison would otherwise first encounter after replay.
        if depth > 32:
            raise ValueError("probe reference nesting is too deep")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("non-finite number in probe reference")
        if isinstance(value, (dict, list)):
            for item in value.values() if isinstance(value, dict) else value:
                check(item, depth + 1)

    with path.open("rb") as stream:
        data = stream.read(MAX_REPORT_BYTES + 1)
    if len(data) > MAX_REPORT_BYTES:
        raise ValueError("probe reference exceeds 64 MiB")
    try:
        report = json.loads(data, object_pairs_hook=unique)
    except RecursionError:
        raise ValueError("probe reference nesting is too deep") from None
    check(report)
    if isinstance(report, dict) and report.get("schema") in VISIT_SCHEMAS:
        validate_visits(report)
    else:
        validate_probes(report)
    return report


def _trace_options(parser, args):
    if args.explain and not (args.all_visits and args.probe):
        parser.error("--explain requires --all-visits and --probe FILE FUNCTION ID")
    if args.caller_depth is None:
        args.caller_depth = 1
    elif not args.explain or not 1 <= args.caller_depth <= MAX_CALLER_DEPTH:
        parser.error(f"--caller-depth requires --explain and a limit of 1..{MAX_CALLER_DEPTH}")
    if args.return_depth is None:
        args.return_depth = 1
    elif not args.returns or not 1 <= args.return_depth <= MAX_RETURN_DEPTH:
        parser.error(f"--return-depth requires --returns and a limit of 1..{MAX_RETURN_DEPTH}")
    if args.returns:
        args.arithmetic = True
    if args.arithmetic and args.caller_depth < 2:
        parser.error("--arithmetic requires --explain and --caller-depth of at least 2")
    if args.max_differences is not None:
        if not args.all_visits or not args.against or not 0 <= args.max_differences <= MAX_DIFFERENCES:
            parser.error(f"--max-differences requires --all-visits --against and a limit of 0..{MAX_DIFFERENCES}")
    else:
        args.max_differences = 8
    if not args.all_visits and args.probe is None and args.hits is None and args.frames is None:
        return None
    if args.max_sites is not None or args.require_all:
        parser.error("--max-sites and --require-all apply only to site sweeps")
    if args.all_visits and args.save and args.against:
        parser.error("choose either --save or --against for --all-visits")
    if not args.all_visits and args.hits is None:
        args.hits = 8
    if args.frames is None:
        args.frames = 1
    if args.hits is not None and not 2 <= args.hits <= _rerun.MAX_PROBE_HITS:
        parser.error(f"expected --hits 2..{_rerun.MAX_PROBE_HITS}")
    if not 1 <= args.frames <= MAX_FRAMES:
        parser.error(f"expected --frames 1..{MAX_FRAMES}")
    if args.probe is not None:
        source, function, number = args.probe
        if not number.isascii() or not number.isdecimal() or len(number) > 10:
            parser.error("expected a positive graph node ID")
        return _trace_target(source, None, (function, int(number)))
    if args.line and len(args.line) == 1:
        return _trace_target(*args.line[0], None)
    parser.error("a trace requires one --line FILE:N or --probe FILE FUNCTION ID")


def _summary(report):
    if report["schema"] in VISIT_SCHEMAS:
        rows = report["frames"]
        counts = [row["probe_count"] for row in rows]
        return dict(schema="nil.visits-summary.v1", frames=len(rows), counts=counts, visits=sum(counts),
                    instructions=sum(row["instructions"] for row in rows))
    if report["schema"] == TRACE_SCHEMA:
        rows = report["frames"]
        visits = sum(row["probe_count"] for row in rows)
        sampled = sum(len(row["hits"]) for row in rows)
        field = "locals" if "line" in report["target"] else "values"
        return dict(schema="nil.trace-summary.v1", frames=len(rows), visits=visits,
                    sampled_hits=sampled, omitted_hits=visits - sampled,
                    visible_values=sum(len(hit[field]) for row in rows for hit in row["hits"]),
                    instructions=sum(row["instructions"] for row in rows))
    lines = report["schema"] == LINE_SCHEMA
    probes = report["matching_probes"]
    field = "locals" if lines else "values"
    return dict(schema="nil.lines-summary.v1" if lines else "nil.probes-summary.v1",
                probes=len(probes), visible_values=sum(len(p[field]) for p in probes.values()),
                instructions=sum(report["instructions"].values()))


def main(argv=None, *, sdk=None, prog=None):
    parser = _Parser(prog=prog, description=__doc__, allow_abbrev=False,
                     epilog="Pass guest arguments after --. Each replay repeats external effects. "
                            "Only selected globals are restored. Use a deterministic test workload.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("entry", nargs="?", type=Path, help="Ny, Matrix or Hivemind entry file")
    target.add_argument("--project", type=Path, metavar="DIR", help="run a Djinn project")
    parser.add_argument("--djinn", type=Path, help="override the project's Djinn driver")
    parser.add_argument("-I", dest="includes", metavar="DIR", type=Path, action="append",
                        default=[], help="add an import directory for a direct entry")
    parser.add_argument("--state", action="append", default=[], metavar="NAME",
                        help="restore a mutable global before each sweep replay or at trace start (repeatable)")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--lines", action="store_true", help="compare executed Ny and Matrix lines and checkpoint state")
    scope.add_argument("--line", metavar="FILE:N", type=_line, action="append",
                       help="compare one entry-relative source line (repeatable, one-based)")
    scope.add_argument("--function", metavar="NAME", help="probe a single function name across graph files")
    scope.add_argument("--probe", nargs=3, metavar=("FILE", "FUNCTION", "ID"),
                       help="trace one graph node at an entry-relative path")
    coverage = parser.add_mutually_exclusive_group()
    coverage.add_argument("--hits", type=int, help="retain the first 2..128 visits per frame at one site (default 8 in traces)")
    coverage.add_argument("--all-visits", action="store_true",
                          help="fingerprint every visit to one site, up to 65536 per frame")
    parser.add_argument("--explain", action="store_true",
                        help="record direct callers and trace changed graph inputs with --all-visits --probe")
    parser.add_argument("--caller-depth", type=int, metavar="N",
                        help=f"follow forwarded parameters through 1..{MAX_CALLER_DEPTH} observed calls with --explain (default 1)")
    parser.add_argument("--return-depth", type=int, metavar="N",
                        help="follow up to 1..8 nested completed graph calls with --returns (default 1)")
    parser.add_argument("--returns", action="store_true",
                        help="trace completed numeric graph calls at depth 2..8 (implies --arithmetic)")
    parser.add_argument("--arithmetic", action="store_true",
                        help="trace numeric operands in intermediate graph calls with --explain --caller-depth 2..8")
    parser.add_argument("--max-differences", type=int, metavar="N",
                        help="keep 0..128 differences with --all-visits --against (default 8), count all")
    parser.add_argument("--frames", type=int, help="trace one site for 1..120 consecutive runs after warmup")
    parser.add_argument("--probe-limit", type=int,
                        help="bound on upstream nodes and edges per site (default 32)")
    parser.add_argument("--max-sites", type=int,
                        help="reject a larger capture instead of sampling (default 128)")
    parser.add_argument("--timeout", type=float, default=30, help="seconds per live operation (default 30)")
    parser.add_argument("--require-all", action="store_true",
                        help="require every upstream value to be visible for straight-line graphs")
    parser.add_argument("--against", type=Path, metavar="FILE", help="compare with a saved report")
    parser.add_argument("--save", type=Path, metavar="FILE",
                        help="write a new private reference, using fingerprints with --all-visits")
    parser.add_argument("--details", action="store_true",
                        help="include private data, limited to changed current inputs on an all-visit comparison")
    argv = list(sys.argv[1:] if argv is None else argv)
    cut = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:cut])
    if args.djinn and not args.project:
        parser.error("--djinn requires --project")
    if args.project and args.includes:
        parser.error("Djinn resolves include paths for --project, omit -I")
    if args.save and os.path.lexists(args.save):
        parser.error("choose a new --save file")
    if args.function == "":
        parser.error("--function needs a nonempty name")
    line_mode = args.lines or args.line is not None
    if line_mode and (args.probe_limit is not None or args.require_all):
        parser.error("--probe-limit and --require-all apply only to graph probes")
    if args.probe_limit is not None and not 1 <= args.probe_limit <= _rerun.MAX_PROBE_LIMIT:
        parser.error(f"--probe-limit must be between 1 and {_rerun.MAX_PROBE_LIMIT}")
    if args.max_sites is not None and not 1 <= args.max_sites <= MAX_SITES:
        parser.error(f"--max-sites must be between 1 and {MAX_SITES}")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive and finite")
    try:
        trace = _trace_options(parser, args)
        if args.max_sites is None:
            args.max_sites = 128
        selection = _selection(args.line, args.max_sites)
        if args.state:
            _rerun.inspect(0, 0, args.state)
    except ValueError as error:
        parser.error(str(error))

    try:
        # Check the saved data before running even the warmup frame.
        reference = _reference(args.against) if args.against else None
        if reference and (reference["schema"] in VISIT_SCHEMAS) != args.all_visits:
            parser.error("choose the same --all-visits mode as the reference")
        if reference and (reference["schema"] in EXPLAINED_SCHEMAS) != args.explain:
            parser.error("choose the same --explain mode as the reference")
        if reference and args.caller_depth != reference.get("caller_depth", 1):
            parser.error("choose the same --caller-depth as the reference")
        if reference and (reference["schema"] in RETURN_SCHEMAS) != args.returns:
            parser.error("choose the same --returns mode as the reference")
        if reference and reference.get("return_depth", 1) != args.return_depth:
            parser.error("choose the same --return-depth as the reference")
        if reference and (reference["schema"] in CALCULATED_SCHEMAS) != args.arithmetic:
            parser.error("choose the same --arithmetic mode as the reference")
        if reference and (reference["schema"] in (TRACE_SCHEMA, *VISIT_SCHEMAS)) != (trace is not None):
            parser.error("choose the same trace or sweep mode as the reference")
        if reference and trace:
            if (trace != reference["target"] or reference.get("hit_limit") != args.hits
                    or len(reference["frames"]) != args.frames
                    or set(args.state) != reference["frames"][0]["state"].keys()):
                parser.error("use the same target, frame count, coverage and --state as the reference")
        elif reference and (reference["schema"] == LINE_SCHEMA) != line_mode:
            parser.error("choose the same graph or line mode as the reference")
        elif reference and line_mode:
            if reference["selection"] != selection:
                parser.error("use the same --lines or --line selection as the reference")
            if set(args.state) != reference["state"].keys():
                parser.error("use the same --state names as the line reference")
        if reference and reference.get("function") != args.function:
            parser.error("use the same --function selection as the reference")
        with LiveSession(args.entry, project=args.project, djinn=args.djinn, includes=args.includes, sdk=sdk,
                         args=argv[cut + 1:], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         wait_for_fix=False, profile="counts", stdout_limit=_rerun.MAX_STDOUT,
                         probe_limit=args.probe_limit or 32, probe_hits=args.hits or 1,
                         probe_stream=args.all_visits, probe_caller=args.explain,
                         caller_depth=args.caller_depth, probe_arithmetic=args.arithmetic,
                         probe_returns=args.returns, return_depth=args.return_depth) as vm:
            vm.wait(timeout=args.timeout)
            mark = vm.checkpoint(*args.state, timeout=args.timeout) if args.state else None
            if args.all_visits and reference is not None:
                result = compare_visits(vm, reference, mark, max_differences=args.max_differences,
                                        details=args.details, timeout=args.timeout)
                print(json.dumps(result, separators=(",", ":"), allow_nan=False),
                      file=sys.stdout if result["matched"] else sys.stderr)
                return 0 if result["matched"] else 1
            if trace:
                probe = (trace["function"], trace["id"]) if "id" in trace else None
                capture = capture_visits if args.all_visits else capture_trace
                result = capture(vm, mark, source=trace["file"], line=trace.get("line"),
                                 probe=probe, frames=args.frames, timeout=args.timeout)
            elif line_mode:
                result = capture_lines(vm, mark, lines=args.line, max_sites=args.max_sites, timeout=args.timeout)
            else:
                result = capture_probes(vm, mark, function=args.function, max_sites=args.max_sites,
                                        require_all=args.require_all, timeout=args.timeout)
        if reference is not None:
            compare_probes(result, reference)
        if args.save:
            _save(args.save, result)
        if not args.details:
            result = _summary(result)
            if reference is not None:
                result["matched"] = True
        # ASCII JSON plus one newline must fit the next --against read.
        line = json.dumps(result, separators=(",", ":"), allow_nan=False)
        if len(line) + 1 > MAX_REPORT_BYTES:
            raise ValueError("probe report exceeds 64 MiB")
        print(line)
    except ProbeMismatch as error:
        diagnostic = {"error": str(error), "field": error.field, "site": error.site}
        for name in ("frame", "hit", "local"):
            if getattr(error, name) is not None:
                diagnostic[name] = getattr(error, name)
        print(json.dumps(diagnostic), file=sys.stderr)
        return 1
    except (KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
