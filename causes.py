"""Explain a changed graph preview using data edges and observed positional calls."""
from __future__ import annotations

import base64
from collections import deque, namedtuple
import hashlib
import re
import struct

from . import arithmetic, returns
from .regression import MAX_REPORT_BYTES, _json
from .session import MAX_CALLER_DEPTH, _valid_caller

# Code zero means that the VM could not verify a direct caller. Each frame
# stores two bytes per visit, regardless of the number of arguments.
_MAX_CALLERS = 4096
_MAX_PATHS = 65535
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
            if not 1 <= key <= len(graph.parameters(caller["function"])):
                raise ValueError("Unknown caller input")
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
                     or (item[2] == "param") != (item[1] is None)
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


def validate_paths(paths, depth, table):
    """Paths and sites are both numbered at first use. Recursion may repeat a site."""
    if (type(depth) is not int or not 2 <= depth <= MAX_CALLER_DEPTH
            or not isinstance(paths, list) or len(paths) > _MAX_PATHS):
        raise ValueError("Invalid visit caller depth or paths")
    seen = set()
    last = 0
    for path in paths:
        if not isinstance(path, list) or not 1 <= len(path) <= depth:
            raise ValueError("Invalid visit caller path length")
        for code in path:
            if type(code) is not int or not 1 <= code <= min(last + 1, len(table)):
                raise ValueError("Invalid visit caller path index")
            last = max(last, code)
        key = tuple(path)
        if key in seen:
            raise ValueError("Duplicate visit caller path")
        seen.add(key)
    if last != len(table):
        raise ValueError("Unused visit caller")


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


def _site_key(site):
    return site["file"], site.get("function"), site.get("id"), site.get("line")


def _argument(old, inputs, slot):
    if slot >= len(inputs) or len(inputs) != len(old["inputs"]):
        return None
    before, previous = old["inputs"][slot]
    after, digest, op, operator = inputs[slot]
    kind = ("rewired" if before != after else
            "definition_changed" if previous != digest else "same_source")
    argument = dict(slot=slot, before=before, after=after, op=op, kind=kind)
    if operator is not None:
        argument["operator"] = operator
    return argument


_Completed = namedtuple("_Completed", "spec values children current")


class Callers:
    """One dictionary of call sites per revision and optionally one of observed paths."""

    def __init__(self, reference, depth=1, *, calculations=False, completed=False):
        self.reference = reference
        self.return_depth = reference.get("return_depth", 1) if reference else 1
        self.depth = depth
        groups = returns.Groups() if completed and reference is None else None
        self.recording = arithmetic.Recording(groups) if calculations and reference is None else None
        self.replay = arithmetic.Replay(reference) if calculations and reference is not None else None
        self.table = []
        self.index = {}
        self.size = len(',"caller_table":[]')
        if depth > 1:
            self.paths = []
            self.path_index = {}
            self.size += len(',"caller_paths":[]')

    def start(self, expected):
        self.current = {}
        if expected is None:
            self.codes = bytearray()
            if self.recording:
                self.recording.start()
        else:
            column = "caller_paths" if self.depth > 1 else "caller_table"
            self.codes = decode_callers(expected, self.reference[column])
            if self.replay:
                self.replay.start(expected, self.codes)

    def _site(self, site, inputs):
        key = _site_key(site)
        if key in self.current:
            if inputs is not None:
                raise ValueError("Repeated live call bindings")
            return self.index[key]
        if "line" in site and inputs is None:
            inputs = []
        if not _valid_inputs(inputs, live=True) or ("line" in site and inputs):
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
        return self.index[key]

    def _path(self, event, direct, remaining):
        # Site IDs are local to each revision. A shared prefix or a recursive
        # activation need not duplicate the positional producer fingerprints.
        bindings = event.get("_ancestor_inputs", {})
        path = (direct, *(self._site(site, bindings.get(str(i)))
                          for i, site in enumerate(event["ancestors"])))
        if self.reference is not None:
            return  # Replay compares resolved identities, never dictionary indices.
        if self.recording:
            self.recording.append(path[:-1], event["_arithmetic"], remaining - self.size, event.get("_returns"))
        if path not in self.path_index:
            if len(self.paths) >= _MAX_PATHS:
                raise ValueError("More than 65535 distinct visit caller paths")
            self.size += len(_json(path)) + bool(self.paths)
            if self.size > MAX_REPORT_BYTES:
                raise ValueError("Visit caller paths exceed 64 MiB")
            self.paths.append(list(path))
            self.path_index[path] = len(self.paths)
        return self.path_index[path]

    def observe(self, event, remaining=MAX_REPORT_BYTES):
        site = event["caller"]
        code = 0
        if site is not None:
            code = self._site(site, event.get("_caller_inputs"))
            if self.depth > 1:
                code = self._path(event, code, remaining)
        if self.reference is None:
            self.codes.extend(_CODE.pack(code))

    def encoded(self):
        return base64.b64encode(self.codes).decode("ascii")

    def _stop(self, target, reason):
        target["stop"] = reason
        self.partial = True

    def _returned(self, target, key, pair, event, path, level, stack=()):
        """Descend by actual CALL site, never by helper name or result alone."""
        if len(stack) >= self.return_depth:
            self._stop(target, "return_depth_limit")
            return
        if stack:
            old = stack[-1].children.get(key)
            current = next((r for r in stack[-1].current["children"] if r["call"] == key), None)
        else:
            old = self.completed[level].get(key)
            current = self.outcomes[level].get(key)
        if not old or not current:
            self._stop(target, "return_unavailable")
            return
        frame = _Completed(*old, current)
        if frame.spec["site"] != current["site"] or frame.spec["root"] != current["root"]:
            self._stop(target, "return_changed")
            return
        branches, stop = arithmetic.changes(frame.spec["root"], frame.values, current["nodes"],
                                            pair, returned=True)
        if not branches:
            self._stop(target, stop or "return_unavailable")
            return
        result = target["returned"] = dict(site=frame.spec["site"], root=frame.spec["root"])
        self._branches(result, branches, stop, event, path, level, stack + (frame,))

    def _branches(self, target, branches, stop, event, path, level, stack=()):
        if stop:
            self._stop(target, stop)
        for operand, values in branches:
            # Bound the entire expanded explanation, including shared inputs.
            if self.budget == 0:
                self._stop(target, "trace_limit")
                return
            self.budget -= 1
            target.setdefault("operands", []).append(operand)
            if operand["kind"] != "value_changed":
                continue
            if operand["op"] == "call":
                self._returned(operand, operand["id"], values, event, path, level, stack)
            elif operand["op"] == "param":
                self._parameter(operand, values, event, path, level, stack)

    def _parameter(self, operand, pair, event, path, level, stack):
        """Map positional arguments out of completed frames, then resume the live stack."""
        target = operand
        argument = dict(kind="same_source", op="param", after=operand["id"])
        for index in reversed(range(len(stack))):
            frame = stack[index]
            if index + 1 < len(stack):
                # The RET belongs to the child. Its CALL belongs to the
                # enclosing graph, which can reuse the same numeric node ID.
                if index:
                    owner = stack[index - 1].spec["site"]
                else:
                    owner = event["ancestors"][level - 1] if level else event["caller"]
                target = dict(caller=dict(owner, id=frame.spec["call"]))
                operand.setdefault("upstream", []).append(target)
            argument = _argument(frame.spec, frame.current["inputs"], argument["after"] - 1)
            if argument is None:
                self._stop(target, "argument_unavailable")
                return
            target["argument"] = argument
            if argument["kind"] != "same_source":
                return
            if index and argument["op"] != "param":
                # The parent calculated this input before entering the helper.
                # Its other completed calls are siblings of this one.
                parent = stack[index - 1]
                if argument["op"] == "call":
                    self._returned(target, argument["after"], pair, event, path, level, stack[:index])
                else:
                    branches, stop = arithmetic.changes(argument["after"], parent.values,
                                                        parent.current["nodes"], pair)
                    self._branches(target, branches, stop, event, path, level, stack[:index])
                return
        self._follow(operand, argument, event, path, level=level, pair=pair, target=target,
                     allow_return=not stack or self.return_depth > 1)

    def _follow(self, origin, argument, event, path, *, level=0, pair=None, target=None, allow_return=True):
        """Continue a common parameter, or branch at measured arithmetic operands."""
        if target is None:
            target = origin
        for i in range(level, self.depth):
            if argument["kind"] != "same_source":
                return
            completed = (argument["op"] == "call" and self.replay and self.replay.groups is not None
                         and (allow_return or i > level))
            computed = argument["op"] != "param"
            if computed:
                if not self.replay:
                    return
                if not completed and not arithmetic.supported(argument["op"], argument.get("operator")):
                    target["stop"] = "unsupported_operation"
                    self.partial = True
                    return
            if i + 1 == self.depth:
                origin["stop"] = "depth_limit"
                self.partial = True
                return
            if i >= len(event["ancestors"]) or i + 1 >= len(path):
                origin["stop"] = "caller_unavailable"
                self.partial = True
                return
            if completed:
                self._returned(target, argument["after"], pair, event, path, i)
                return
            if computed:
                calls = ()
                if self.outcomes and (allow_return or i > level):
                    calls = self.outcomes[i].keys() | self.completed[i].keys()
                branches, stop = arithmetic.changes(argument["after"], self.previous[i],
                                                    event["_arithmetic"][i], pair, calls=calls)
                self._branches(target, branches, stop, event, path, i)
                return
            site = event["ancestors"][i]
            old = self.reference["caller_table"][path[i + 1] - 1]
            if site != old["site"]:
                origin["stop"] = "caller_changed"
                self.partial = True
                return
            target = dict(caller=site)
            origin.setdefault("upstream", []).append(target)
            if "line" in site:
                return  # A Ny or Matrix location cannot establish a graph slot.
            inputs = self.current[_site_key(site)]
            argument = _argument(old, inputs, argument["after"] - 1)
            if argument is None:
                origin["stop"] = "argument_unavailable"
                self.partial = True
                return
            target["argument"] = argument

    def explain(self, event, changed, pairs=None):
        site = event["caller"]
        code, = _CODE.unpack_from(self.codes, (event["hit"] - 1) * _CODE.size)
        path = self.reference["caller_paths"][code - 1] if code and self.depth > 1 else [code]
        old = self.reference["caller_table"][path[0] - 1] if code else None
        if self.reference["topology"] != topology(event):
            return dict(status="graph_changed", caller=site, origins=[])
        origins, partial = _origins(event, changed)
        status = "partial" if partial or not origins else "traced"
        if site is None or old is None:
            status = "caller_unavailable"
        elif old["site"] != site:
            status = "caller_changed"
        elif "id" in site:
            inputs = self.current[_site_key(site)]
            self.partial = False
            if self.replay:
                self.previous, self.completed = self.replay.read(event["hit"], path)
                self.outcomes = [{item["call"]: item for item in group} for group in event.get("_returns", ())]
                self.budget = 128
            for origin in origins:
                if origin["op"] != "param":
                    continue
                argument = _argument(old, inputs, origin["id"] - 1)
                if argument is None:
                    status = "partial"
                    continue
                origin["argument"] = argument
                if self.depth > 1:
                    pair = pairs.get(str(origin["id"])) if self.replay else None
                    self._follow(origin, argument, event, path, pair=pair)
            if self.partial:
                status = "partial"
        return dict(status=status, caller=site, origins=origins)
