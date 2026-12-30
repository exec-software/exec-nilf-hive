"""Match a completed graph call to the value used by a suspended caller."""
from __future__ import annotations

import math
import os
from pathlib import Path
import struct

from . import arithmetic
from .regression import _json

_MAX_CALLS = 8
_MAX_RECORDS = 32
_MAX_GROUPS = 4096
_MAX_NODES = 256
_MAX_INPUTS = 1024
_CODE = struct.Struct("!H")


def _scalar(value):
    return (type(value) is int and -(1 << 63) <= value < 1 << 63
            or type(value) is float and math.isfinite(value))


def _check_wire(rows, locations, *, depth=1):
    if not isinstance(rows, list) or len(rows) != len(locations) - 1:
        raise ValueError("Invalid completed caller count")
    fields = {"line", "file", "return_line", "value", "numbers"}
    if depth > 1:
        fields.add("children")

    def check(row, levels, budget):
        if not isinstance(row, list) or len(row) > min(_MAX_CALLS, budget) or (row and not levels):
            raise ValueError("Invalid completed call list")
        budget -= len(row)
        seen = set()
        for item in row:
            if (not isinstance(item, dict) or set(item) != fields
                    or not isinstance(item["file"], str) or not os.path.isabs(item["file"])
                    or not item["file"].endswith(".hvb") or "\0" in item["file"]
                    or len(item["file"].encode()) > 16384
                    or not all(type(n) is int and 1 <= n <= 0x7fffffff for n in (item["line"], item["return_line"]))
                    or item["line"] in seen or not _scalar(item["value"])
                    or not isinstance(item["numbers"], dict) or len(item["numbers"]) > 32):
                raise ValueError("Invalid completed call")
            seen.add(item["line"])
            for name, number in item["numbers"].items():
                if (not isinstance(name, str) or "\0" in name or not 1 <= len(name.encode()) <= 128
                        or not _scalar(number)):
                    raise ValueError("Invalid completed call number")
            if depth > 1:
                budget = check(item["children"], levels - 1, budget)
        return budget

    for row, owner in zip(rows, locations):
        if row and (not owner or not owner["file"].endswith(".hvb")):
            raise ValueError("Invalid completed caller")
        check(row, depth, _MAX_RECORDS)


def _plan(sources, owner, site, item, candidates, *, chains):
    from .causes import _MAX_ARGUMENTS, argument_sources
    from .live import _caller

    # Only inspect the already checked image. The path in a VM event is
    # never permission to load a file, even if the workspace has changed.
    call = _caller(dict(file=owner, line=item["line"]), sources)
    if (not call or call.get("function") != site["function"] or call["id"] not in candidates
            or item["file"] not in sources.graphs):
        return None
    graph = sources.graphs[item["file"]]
    ret = sources.location(item["file"], item["return_line"])
    if (ret["op"] != "ret" or ret["line"] != item["return_line"]
            or len(graph._functions.get(ret["function"], ())) != 1
            or sources.graph_digests.get(ret["file"]) != sources.digests.get(Path(item["file"]))):
        return None
    branch = graph._graph(ret["function"])[ret["id"]]
    caller = sources.graphs[owner]
    if len(caller._graph(call["function"])[call["id"]]["inputs"]) > _MAX_ARGUMENTS:
        return None
    args = argument_sources(caller, call)
    if len(branch["inputs"]) != 1 or len(args) != len(graph.parameters(ret["function"])):
        return None
    root, = branch["inputs"]
    location = dict(file=os.path.relpath(item["file"], sources.root), function=ret["function"], id=ret["id"])
    nodes = arithmetic.plan(graph, location, roots=[root], chains=chains)
    if not nodes or nodes[0][1][0] != root:
        return None
    return dict(call=call["id"], site=location, root=root, inputs=args), nodes


def resolve(rows, locations, sites, numbers, sources, plans, *, depth=1):
    """Keep only consumed results in the activation that actually used them."""
    _check_wire(rows, locations, depth=depth)
    chains = depth > 1
    remaining = _MAX_NODES
    inputs_left = _MAX_INPUTS

    def match(row, file, line, site, values, parent_plan):
        nonlocal remaining, inputs_left
        matches = []
        if not row or "id" not in site:
            return matches
        if chains:
            candidates = {node[0] for _, node in parent_plan if node[1] == "call"}
        else:
            candidates = set(sources.graphs[file]._graph(site["function"])[site["id"]]["inputs"])
            candidates.update(node[0] for _, node in parent_plan if node[1] == "opaque")
        for item in row:
            key = ("return", file, line, item["line"], item["file"], item["return_line"])
            if key not in plans:
                plans[key] = _plan(sources, file, site, item, candidates, chains=chains)
            if not plans[key]:
                continue
            info, nodes = plans[key]
            # A call can share both its return instruction and numeric value
            # with a sibling. Match the stored result at this exact site.
            value = item["value"]
            if (len(nodes) > remaining or len(info["inputs"]) > inputs_left
                    or _json(values.get(f'__hvb_{info["call"]}')) != _json(value)):
                continue
            bindings = item["numbers"]
            name = nodes[0][0]
            if name in bindings and _json(bindings[name]) != _json(value):
                continue
            bindings = {**bindings, name: value}
            result = dict(info, nodes=arithmetic.observe(nodes, bindings))
            remaining -= len(nodes)
            inputs_left -= len(info["inputs"])
            if chains:
                result["children"] = match(item["children"], item["file"], item["return_line"],
                                           info["site"], bindings, nodes)
            matches.append(result)
        matches.sort(key=lambda item: item["call"])
        return matches

    return [match(row, loc["file"], loc["line"], site, values, plans.get((loc["file"], loc["line"]), ()))
            for row, loc, site, values in zip(rows, locations, sites[:-1], numbers)]


def _walk(group):
    for record in group:
        yield record
        if "children" in record:
            yield from _walk(record["children"])


def _valid_group(group, *, live, depth=1, parent=None, level=1, budget=None):
    from .causes import _valid_inputs
    from .session import _valid_caller
    if budget is None:
        budget = [_MAX_RECORDS]
    if not isinstance(group, list) or len(group) > min(_MAX_CALLS, budget[0]) or (group and level > depth):
        return False
    budget[0] -= len(group)
    fields = {"call", "site", "root", "inputs", "nodes"}
    if depth > 1:
        fields.add("children")
        observed = {n[0]: n for n in parent}
        definitions = {n[0]: n[4 if live else 1] for n in parent}
    last = 0
    for item in group:
        if (not isinstance(item, dict) or set(item) != fields
                or not arithmetic._key(item["call"]) or item["call"] <= last
                or not arithmetic._key(item["root"]) or not _valid_caller(item["site"])
                or not item["site"] or "id" not in item["site"]
                or not _valid_inputs(item["inputs"], live=live)):
            return False
        last = item["call"]
        nodes = item["nodes"]
        if live:
            if not nodes or not arithmetic.valid_observation(nodes, chains=depth > 1) or nodes[0][-1] is None:
                return False
        else:
            if not isinstance(nodes, list) or not 1 <= len(nodes) <= arithmetic._MAX_NODES:
                return False
            seen = set()
            for node in nodes:
                if (not isinstance(node, list) or len(node) != 2 or not arithmetic._key(node[0])
                        or node[0] in seen or (node[1] is not None and not arithmetic._digest(node[1]))):
                    return False
                seen.add(node[0])
        if nodes[0][0] != item["root"]:
            return False
        if depth > 1:
            # All argument IDs in this group belong to the same activation.
            # A repeated ID must describe one producer, including when it is
            # also present in the parent's arithmetic plan.
            for key, digest, *_ in item["inputs"]:
                if definitions.setdefault(key, digest) != digest:
                    return False
            source = observed.get(item["call"])
            if source is None or (live and (source[1] != "call" or source[5] != nodes[0][5])):
                return False
            if not live and source[1] is None:
                return False
            if not _valid_group(item["children"], live=live, depth=depth, parent=nodes,
                                level=level + 1, budget=budget):
                return False
        if any(row[0] > len(item["inputs"]) for row in nodes if row[4 if live else 1] is None):
            return False
    return True


def valid_event(event, *, depth=1):
    rows = event.get("_returns")
    sites = [event["caller"], *event["ancestors"]]
    return (isinstance(rows, list) and len(rows) == len(sites) - 1
            and all(_valid_group(row, live=True, depth=depth, parent=event["_arithmetic"][i])
                    and (not row or (site and "id" in site)) for i, (row, site) in enumerate(zip(rows, sites)))
            and sum(len(item["nodes"]) for row in rows for item in _walk(row)) <= _MAX_NODES
            and sum(len(item["inputs"]) for row in rows for item in _walk(row)) <= _MAX_INPUTS)


def _identity(group):
    # The same calls at a different nesting or on another return branch
    # form a distinct group even when the visible values agree.
    return tuple((r["call"], r["site"]["file"], r["site"]["function"], r["site"]["id"],
                  _identity(r.get("children", ()))) for r in group)


def _definition(item):
    result = dict(item, inputs=[arg[:2] for arg in item["inputs"]],
                  nodes=[[n[0], n[4]] for n in item["nodes"]])
    if "children" in item:
        result["children"] = [_definition(child) for child in item["children"]]
    return result


class Groups:
    """One two-byte group index per intermediate activation. Zero means no returns."""

    def __init__(self):
        self.table = []
        self.index = {}
        self.size = len(',"return_table":[]')

    def append(self, column, owner, group):
        if not group:
            column.extend(_CODE.pack(0))
            return
        records = [_definition(item) for item in group]
        key = (owner, _identity(records))
        if key not in self.index:
            if len(self.table) >= _MAX_GROUPS:
                raise ValueError("More than 4096 distinct return groups")
            self.size += len(_json([owner, records])) + bool(self.table)
            self.table.append([owner, records])
            self.index[key] = len(self.table)
        index = self.index[key]
        if self.table[index - 1][1] != records:
            raise ValueError("Completed call source changed within one revision")
        column.extend(_CODE.pack(index))


def validate_table(report):
    table = report.get("return_table")
    if not isinstance(table, list) or len(table) > _MAX_GROUPS:
        raise ValueError("Invalid return table")
    seen = set()
    for row in table:
        if (not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int
                or not 1 <= row[0] <= len(report["caller_table"])
                or not row[1] or not _valid_group(row[1], live=False, depth=report.get("return_depth", 1),
                                                 parent=report["calculation_table"][row[0] - 1])):
            raise ValueError("Invalid completed return group")
        site = report["caller_table"][row[0] - 1]
        candidates = {key for key, digest in site["inputs"] if digest is not None}
        candidates.update(key for key, digest in report["calculation_table"][row[0] - 1] if digest is not None)
        key = (row[0], _identity(row[1]))
        if key in seen or any(r["call"] not in candidates for r in row[1]):
            raise ValueError("Duplicate or unrelated completed return group")
        seen.add(key)


def _layout(group, parent):
    """Locate the required root words relative to the owning activation."""
    # Each v6 root aliases the corresponding call value of its parent.
    # Resolve offsets once per dictionary group, outside the visit loop.
    offset = len(parent)
    roots = set()
    inputs = nodes = 0

    def add(items, positions):
        nonlocal offset, inputs, nodes
        for item in items:
            inputs += len(item["inputs"])
            nodes += len(item["nodes"])
            if "children" in item:
                root = positions[item["call"]]
                local = {item["root"]: root}
                for key, _ in item["nodes"][1:]:
                    local[key] = offset
                    offset += 1
                add(item["children"], local)
            else:
                root = offset
                offset += len(item["nodes"])
            roots.add(root)

    add(group, {key: i for i, (key, _) in enumerate(parent)})
    return offset - len(parent), roots, inputs, nodes


def validate_frame(report, row, codes, used, widths):
    paths, groups = report["caller_paths"], report["return_table"]
    slots = sum(len(paths[k - 1]) - 1 for k, in _CODE.iter_unpack(codes) if k)
    column = arithmetic._decode(row["returns"], slots * _CODE.size)
    layouts = [(0, (), 0, 0)] + [_layout(group, report["calculation_table"][owner - 1])
                                 for owner, group in groups]
    total = 0
    for index, in _CODE.iter_unpack(column):
        if index >= len(layouts):
            raise ValueError("Invalid completed return index")
        total += layouts[index][0]
    raw = arithmetic.validate_frame(widths, row, codes, total)
    word = arithmetic._word(row)
    entries = _CODE.iter_unpack(column)
    offset = 0
    for code, in _CODE.iter_unpack(codes):
        if not code:
            continue
        width = inputs = 0
        for owner in paths[code - 1][:-1]:
            start = offset
            offset += len(report["calculation_table"][owner - 1]) * word.size
            index, = next(entries)
            if not index:
                continue
            if index > len(used) + 1 or groups[index - 1][0] != owner:
                raise ValueError("Invalid completed return index")
            used.add(index)
            length, roots, ninputs, nodes = layouts[index]
            inputs += ninputs
            width += nodes
            if any(word.unpack_from(raw, start + k * word.size)[0] == 0 for k in roots):
                raise ValueError("Missing completed return result")
            offset += length * word.size
        if width > _MAX_NODES or inputs > _MAX_INPUTS:
            raise ValueError("Excessive completed return evidence")
