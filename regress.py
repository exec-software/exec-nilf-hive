"""Replay executed Hivemind graph sites and compare their visible inputs."""

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys

from . import _rerun
from .profile import _save
from .regression import (MAX_REPORT_BYTES, MAX_SITES, ProbeMismatch,
                         capture_probes, compare_probes, validate_probes)
from .session import LiveSession


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, json.dumps({"error": message}) + "\n")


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
    validate_probes(report)
    return report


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
                        help="restore this mutable global after warmup before each replay (repeatable)")
    parser.add_argument("--probe-limit", type=int, default=32,
                        help="bound on upstream nodes and edges per site (default 32)")
    parser.add_argument("--max-sites", type=int, default=128,
                        help="reject a larger capture instead of sampling (default 128)")
    parser.add_argument("--function", metavar="NAME", help="probe a single function name across graph files")
    parser.add_argument("--timeout", type=float, default=30, help="seconds per live operation (default 30)")
    parser.add_argument("--require-all", action="store_true",
                        help="require every upstream value to be visible for straight-line graphs")
    parser.add_argument("--against", type=Path, metavar="FILE", help="compare with a saved report")
    parser.add_argument("--save", type=Path, metavar="FILE",
                        help="write a detailed reference with values and output to a new private file")
    parser.add_argument("--details", action="store_true", help="include guest output and debugger values")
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
    if not 1 <= args.probe_limit <= _rerun.MAX_PROBE_LIMIT:
        parser.error(f"--probe-limit must be between 1 and {_rerun.MAX_PROBE_LIMIT}")
    if not 1 <= args.max_sites <= MAX_SITES:
        parser.error(f"--max-sites must be between 1 and {MAX_SITES}")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive and finite")
    if args.state:
        try:
            _rerun.inspect(0, 0, args.state)
        except ValueError as error:
            parser.error(str(error))

    try:
        # Check the saved data before running even the warmup frame.
        reference = _reference(args.against) if args.against else None
        if reference and reference.get("function") != args.function:
            parser.error("use the same --function selection as the reference")
        with LiveSession(args.entry, project=args.project, djinn=args.djinn, includes=args.includes, sdk=sdk,
                         args=argv[cut + 1:], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         wait_for_fix=False, profile="counts", stdout_limit=_rerun.MAX_STDOUT,
                         probe_limit=args.probe_limit) as vm:
            vm.wait(timeout=args.timeout)
            mark = vm.checkpoint(*args.state, timeout=args.timeout) if args.state else None
            result = capture_probes(vm, mark, function=args.function, max_sites=args.max_sites,
                                    require_all=args.require_all, timeout=args.timeout)
        if reference is not None:
            compare_probes(result, reference)
        if args.save:
            _save(args.save, result)
        if not args.details:
            probes = result["matching_probes"]
            result = dict(schema="nil.probes-summary.v1", probes=len(probes),
                          visible_values=sum(len(p["values"]) for p in probes.values()),
                          instructions=sum(result["instructions"].values()))
            if reference is not None:
                result["matched"] = True
        # ASCII JSON plus one newline must fit the next --against read.
        line = json.dumps(result, separators=(",", ":"), allow_nan=False)
        if len(line) + 1 > MAX_REPORT_BYTES:
            raise ValueError("probe report exceeds 64 MiB")
        print(line)
    except ProbeMismatch as error:
        print(json.dumps({"error": str(error), "field": error.field, "site": error.site}),
              file=sys.stderr)
        return 1
    except (KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
