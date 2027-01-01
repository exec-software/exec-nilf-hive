"""Query or edit graph sources with machine-readable output."""

import argparse
import json
from pathlib import Path
import sys

from . import GRAPH_VERSION, REVISION
from .editor import Binary, Call, Rejected, Source
from .origins import OriginMap


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=json.dumps({
        "language": "Hivemind", "revision": REVISION, "graph_version": GRAPH_VERSION,
        "extension": ".hvb"}, separators=(",", ":")))
    parser.add_argument("path", type=Path)
    parser.add_argument("function", nargs="?")
    parser.add_argument("id", nargs="?", type=int)
    parser.add_argument("-I", dest="includes", action="append", default=[])
    parser.add_argument("--origins", type=Path, metavar="MAP",
                        help="include author locations for a node, slice or call query")
    position = parser.add_mutually_exclusive_group()
    position.add_argument("--offset", type=int, help="zero-based diagnostic byte offset")
    position.add_argument("--line", type=int, help="one-based NIL runtime or debugger location")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--diff", type=Path, metavar="OTHER", help="compare two graphs by function and node ID")
    actions.add_argument("--copy-graphs", nargs="+", metavar=("SOURCE", "NAME"),
                         help="copy named graph bodies from another .hvb module")
    actions.add_argument("--calls", action="store_true",
                         help="list named graph call sites, including method calls (default limit 32)")
    parser.add_argument("--target", metavar="NAME", help="filter --calls by exact target name")
    actions.add_argument("--eager-calls", action="store_true",
                         help="find call results used only by one eager select arm")
    actions.add_argument("--find-int", type=int, metavar="INTEGER",
                         help="list matching integer node IDs in one function (default limit 32)")
    actions.add_argument("--int", type=int)
    actions.add_argument("--raw", type=Path, help="read literal bytes directly from a file")
    actions.add_argument("--call", help="redirect an existing call, retaining arguments")
    actions.add_argument("--binary", nargs=3, metavar=("OP", "LEFT_ID", "RIGHT_ID"))
    actions.add_argument("--rewire", nargs=2, type=int, metavar=("SLOT", "TARGET_ID"),
                         help="redirect one zero-based data input")
    actions.add_argument("--slice", choices=("up", "down"),
                         help="trace dependencies (up) or consumers (down)")
    parser.add_argument("--effects", action="store_true", help="include effect edges in the slice")
    parser.add_argument("--limit", type=int,
                        help="cap listed functions, nodes, matching IDs, changes or slice nodes and edges")
    parser.add_argument("--skip", type=int, help="skip this many rows in a listing or literal query")
    publish = parser.add_mutually_exclusive_group()
    publish.add_argument("-o", type=Path, help="write a new sibling .hvb file")
    publish.add_argument("--apply", action="store_true", help="publish the checked edit in place")
    args = parser.parse_args()
    editing = any(x is not None for x in (args.int, args.raw, args.call, args.binary, args.rewire))
    copying = args.copy_graphs is not None
    if copying:
        donor, *names = args.copy_graphs
        if not names or len(names) != len(set(names)):
            parser.error("--copy-graphs needs a source and one or more distinct function names")
        if args.function is not None:
            parser.error("--copy-graphs selects functions after the source path")
    locating = args.offset is not None or args.line is not None
    if locating and (editing or copying or args.function is not None):
        parser.error("a byte location takes the place of a function and ID for queries")
    if editing and args.id is None:
        parser.error("an edit needs a function and node ID")
    if args.find_int is not None and (args.function is None or args.id is not None):
        parser.error("--find-int requires a function without a node ID")
    if args.target is not None and not args.calls:
        parser.error("--target requires --calls")
    call_query = args.calls or args.eager_calls
    if call_query and (locating or args.id is not None):
        parser.error("call queries take a module or function without a location")
    if args.slice and args.id is None and not locating:
        parser.error("a slice needs a function and node ID")
    if args.diff is not None and (locating or args.function is not None):
        parser.error("--diff compares entire source files")
    if args.effects and not args.slice:
        parser.error("--effects requires --slice")
    listing = not copying and not locating and args.id is None and args.diff is None and not args.slice
    if args.skip is not None and not listing:
        parser.error("--skip requires a module or function listing")
    if args.limit is not None and not (listing or args.slice or args.diff is not None):
        parser.error("--limit requires a listing, --slice or --diff")
    if (args.apply or args.o is not None) and not (editing or copying):
        parser.error("publication requires an edit")
    node_query = not editing and (locating or args.id is not None)
    if args.origins is not None and not (node_query or call_query):
        parser.error("--origins requires a read-only node, --slice, --calls or --eager-calls query")
    try:
        source = Source(args.path, includes=args.includes)
        origins = OriginMap.load(args.origins, source) if args.origins is not None else None
        if locating:
            location = source.locate(args.offset if args.offset is not None else args.line - 1)
            if location is None:
                raise ValueError("location is outside graph instructions")
            args.function, args.id = location["function"], location["node"]
        if copying:
            other = Source(donor)
            source = source.replace_graphs({name: other.graph_declaration(name) for name in names})
            result = {"graphs": names}
        elif args.diff is not None:
            result = source.diff(Source(args.diff), limit=32 if args.limit is None else args.limit)
        elif call_query:
            limit = 32 if args.limit is None else args.limit
            if args.calls:
                result = source.calls(args.function, target=args.target, limit=limit, skip=args.skip or 0)
            else:
                result = source.eager_calls(args.function, limit=limit, skip=args.skip or 0)
            if origins is not None:
                for row in result["calls"]:
                    row["origin"] = origins.locate(row["function"], row["call"])
                    if args.eager_calls:
                        row["select_origin"] = origins.locate(row["function"], row["select"])
        elif args.find_int is not None:
            skip = args.skip or 0
            limit = 32 if args.limit is None else args.limit
            if skip < 0 or limit < 0:
                raise ValueError("--skip and --limit must be nonnegative")
            ids = source.literal_ids(args.function, args.find_int)
            result = {"function": args.function, "ids": ids[skip:skip + limit],
                      "total": len(ids), "truncated": skip + limit < len(ids)}
        elif args.function is None and args.limit is None and args.skip is None:
            result = {"functions": source.functions()}
        elif listing:
            result = source.listing(args.function, limit=args.limit, skip=args.skip or 0)
        elif args.slice:
            result = source.slice(args.function, args.id, args.slice, effects=args.effects,
                                  limit=32 if args.limit is None else args.limit)
            if origins is not None:
                result["origins"] = {}
                for key, *_ in result["nodes"]:
                    origin = origins.locate(args.function, key)
                    if origin is not None:
                        result["origins"][str(key)] = origin
        else:
            if args.rewire:
                source = source.rewire(args.function, args.id, *args.rewire)
            elif editing:
                if args.raw is not None:
                    replacement = args.raw.read_bytes()
                elif args.call is not None:
                    replacement = Call(args.call)
                elif args.binary:
                    op, left, right = args.binary
                    replacement = Binary(op, int(left), int(right))
                else:
                    replacement = args.int
                source = source.edit(args.function, {args.id: replacement})
            result = source.node(args.function, args.id)
            if locating:
                result["function"] = args.function
            if origins is not None:
                result["origin"] = origins.locate(args.function, args.id)
        if editing or copying:
            result["saved"] = str(source.save(args.o)) if args.apply or args.o else None
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except Rejected as error:
        print(json.dumps({"diagnostics": error.diagnostics}, separators=(",", ":")), file=sys.stderr)
    except (OSError, RuntimeError, KeyError, ValueError, TypeError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
