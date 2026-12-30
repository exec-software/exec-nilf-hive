"""Explain a changed graph preview using data edges and the observed direct caller."""
from __future__ import annotations

import base64
from collections import deque
import hashlib
import re
import struct

from .regression import MAX_REPORT_BYTES, _json
from .session import _valid_caller

# Code zero means that the VM could not verify a direct caller. Each frame
# stores two bytes per visit, regardless of the number of arguments.
_MAX_CALLERS = 4096
_MAX_ARGUMENTS = 128
_CODE = struct.Struct("!H")


def argument_sources(graph, caller):
    """Describe positional producers from the exact snapshot used for profiling."""
    nodes = graph._graph(caller["function"])
    call = nodes[caller["id"]]
    if call["name"] not in ("g_call", "g_invoke"):
        raise ValueError("Expected a positional graph call")
    if len(call["inputs"]) > _MAX_ARGUMENTS:
        raise ValueError("Caller has more than 128 positional inputs")
    data = memoryview(bytes(graph))
    result = []
    for key in call["inputs"]:
        node = nodes.get(key)
        if node is None:
            # An implicit parameter has no instruction bytes.
            result.append([key, None, "param", None])
            continue
        digest = hashlib.sha256(data[node["offset"]:node["end"]]).hexdigest()
        op = node["name"][2:]
        operator = graph._details(node).get("operator") if op in ("unary", "binary") else None
        result.append([key, digest, op, operator])
    return result


def topology(event):
    # Keep literal payloads and byte offsets out of the identity of a data edge.
    return hashlib.sha256(_json([[n[:2] for n in event["nodes"]], event["edges"]]).encode("ascii")).hexdigest()


def _valid_inputs(inputs, *, live):
    if not isinstance(inputs, list) or len(inputs) > _MAX_ARGUMENTS:
        return False
    for item in inputs:
        if (not isinstance(item, list) or len(item) != (4 if live else 2)
                or type(item[0]) is not int or not 0 < item[0] <= 0xffffffff
                or (item[1] is not None and (not isinstance(item[1], str)
                    or not re.fullmatch("[0-9a-f]{64}", item[1])))):
            return False
        if live and (not isinstance(item[2], str) or not re.fullmatch("[a-z_0-9]+", item[2])
                     or (item[3] is not None and type(item[3]) not in (int, str))):
            return False
    return True


def validate_callers(table):
    if not isinstance(table, list) or len(table) > _MAX_CALLERS:
        raise ValueError("Invalid caller table")
    seen = set()
    for entry in table:
        if (not isinstance(entry, dict) or set(entry) != {"site", "inputs"}
                or entry["site"] is None or not _valid_caller(entry["site"])
                or not _valid_inputs(entry["inputs"], live=False)
                or ("line" in entry["site"] and entry["inputs"])):
            raise ValueError("Invalid visit caller")
        name = _json(entry["site"])
        if name in seen:
            raise ValueError("Duplicate visit caller")
        seen.add(name)


def decode_callers(row, table, used=None):
    encoded = row.get("callers")
    size = row["probe_count"] * _CODE.size
    if not isinstance(encoded, str) or len(encoded) != 4 * ((size + 2) // 3):
        raise ValueError("Incomplete visit callers")
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) != size or base64.b64encode(raw).decode("ascii") != encoded:
        raise ValueError("Invalid visit caller sequence")
    if used is not None:
        for code, in _CODE.iter_unpack(raw):
            if code and code not in used:
                if code > len(table) or code != len(used) + 1:
                    raise ValueError("Invalid visit caller index")
                used.add(code)
    return raw


def _origins(event, changed):
    """One shortest producer-to-root path per first visible change, in slot order."""
    root = event["root"]
    ops = {n[0]: n[1] for n in event["nodes"]}
    edges = {}
    for producer, consumer, slot in event["edges"]:
        edges.setdefault(consumer, []).append((producer, slot))
    todo = deque([[root]])
    seen = {root}
    origins = []
    incomplete = False
    while todo:
        path = todo.popleft()
        node = path[0]
        upstream = edges.get(node, ())
        if ops[node] == "select" and node != root:
            guard = next((str(p) for p, slot in upstream if slot == 0), None)
            value = event["values"].get(guard)
            if type(value) is bool and guard not in changed:
                active = 1 if value else 2
                upstream = [(p, slot) for p, slot in upstream if slot == active]
            else:
                # If branch selection changed, neither arm is a shared
                # explanation. Only the guard can have a common value path.
                upstream = [(p, slot) for p, slot in upstream if slot == 0]
                incomplete = True
        found = False
        for producer, slot in upstream:
            if not isinstance(slot, int):
                incomplete = True  # A region or effect edge is not a positional data input.
                continue
            if str(producer) not in event["values"]:
                incomplete = True
                continue
            if str(producer) in changed:
                found = True
                if producer not in seen:
                    seen.add(producer)
                    todo.append([producer, *path])
        if not found and node != root:
            origins.append(dict(id=node, op=ops[node], path=path))
    return origins, incomplete


class Callers:
    """Per-measurement dictionary. The live side supplies every binding once per run."""

    def __init__(self, reference):
        self.reference = reference
        self.table = []
        self.index = {}
        self.size = len(',"caller_table":[]')

    def start(self, expected):
        self.current = {}
        self.codes = (bytearray() if expected is None else
                      decode_callers(expected, self.reference["caller_table"]))

    def observe(self, event):
        site = event["caller"]
        code = 0
        if site is not None:
            key = (site["file"], site.get("function"), site.get("id"), site.get("line"))
            if key not in self.current:
                inputs = event.get("_caller_inputs") if "id" in site else []
                if not _valid_inputs(inputs, live=True):
                    raise ValueError("Missing or invalid live call inputs")
                self.current[key] = inputs
                entry = dict(site=site, inputs=[item[:2] for item in inputs])
                if key not in self.index:
                    if len(self.table) >= _MAX_CALLERS:
                        raise ValueError("More than 4096 distinct visit callers")
                    self.size += len(_json(entry)) + bool(self.table)
                    if self.size > MAX_REPORT_BYTES:
                        raise ValueError("Visit caller table exceeds 64 MiB")
                    self.table.append(entry)
                    self.index[key] = len(self.table)
                elif self.table[self.index[key] - 1] != entry:
                    raise ValueError("Caller inputs changed within one revision")
            elif "_caller_inputs" in event:
                raise ValueError("Repeated live call bindings")
            code = self.index[key]
        if self.reference is None:
            self.codes.extend(_CODE.pack(code))

    def encoded(self):
        return base64.b64encode(self.codes).decode("ascii")

    def explain(self, event, changed):
        site = event["caller"]
        code, = _CODE.unpack_from(self.codes, (event["hit"] - 1) * _CODE.size)
        old = self.reference["caller_table"][code - 1] if code else None
        if self.reference["topology"] != topology(event):
            return dict(status="graph_changed", caller=site, origins=[])
        origins, partial = _origins(event, changed)
        status = "partial" if partial or not origins else "traced"
        if site is None or old is None:
            status = "caller_unavailable"
        elif old["site"] != site:
            status = "caller_changed"
        elif "id" in site:
            inputs = self.current[(site["file"], site["function"], site["id"], None)]
            for origin in origins:
                if origin["op"] != "param":
                    continue
                slot = origin["id"] - 1
                if slot >= len(inputs) or len(inputs) != len(old["inputs"]):
                    status = "partial"
                    continue
                before, previous = old["inputs"][slot]
                after, digest, op, operator = inputs[slot]
                kind = ("rewired" if before != after else
                        "definition_changed" if previous != digest else "same_source")
                argument = dict(slot=slot, before=before, after=after, op=op, kind=kind)
                if operator is not None:
                    argument["operator"] = operator
                origin["argument"] = argument
        return dict(status=status, caller=site, origins=origins)
