"""Compare observed numeric inputs of intermediate graph calls without evaluating guest code."""
from __future__ import annotations

import base64
from collections import deque
import hashlib
import re
import struct

from .regression import _json

_MAX_NODES = 32
_MAX_NUMBERS = 262144
_INDEX = struct.Struct("!I")
_SHORT = struct.Struct("!H")
_WIDTH = hashlib.sha256().digest_size
_OPERATORS = {"binary": {"+", "-", "*", "/", "%", "mod", "<<", ">>", "&", "|", "^"},
              "unary": {"-", "~"}}


def supported(kind, operator):
    return operator in _OPERATORS.get(kind, ())


def plan(graph, site, *, roots=None, completed=False, chains=False):
    """Index arithmetic call arguments once per executed site, breadth first."""
    name = site["function"]
    nodes = graph._graph(name)
    params = graph.parameters(name)
    data = memoryview(bytes(graph))

    def operator(node):
        if node is not None and node["name"] in ("g_binary", "g_unary"):
            op = graph._details(node)["operator"]
            if supported(node["name"][2:], op):
                return op
        return None

    def calculated(inputs):
        return [key for key in inputs if operator(nodes.get(key)) is not None
                or (chains and key in nodes and nodes[key]["name"] == "g_call")]

    if roots is None:
        inputs = nodes[site["id"]]["inputs"]
        roots = calculated(inputs)
        if completed and not chains:
            # An argument to a completed call can itself be calculated by
            # the suspended frame. Capture it only when it has arithmetic.
            roots.extend(key for key in inputs if key in nodes and nodes[key]["name"] == "g_call"
                         and calculated(nodes[key]["inputs"]))
    queue = deque(roots)
    seen = set()
    result = []
    while queue and len(result) < _MAX_NODES:
        key = queue.popleft()
        if key in seen:
            continue
        seen.add(key)
        node = nodes.get(key)
        if node is None:
            if 1 <= key <= len(params):
                result.append((params[key - 1], [key, "param", None, [], None]))
            continue
        kind = node["name"][2:]
        op = operator(node)
        children = []
        if op is not None:
            children = list(node["inputs"])
            queue.extend(children)
        elif kind not in ("int", "real"):
            # Only a verified return can connect these argument expressions
            # to the call result. Do not create static edges through the call.
            if (completed or chains) and kind == "call":
                queue.extend(calculated(node["inputs"]))
            if not chains or kind != "call":
                kind = "opaque"
        digest = hashlib.sha256(data[node["offset"]:node["end"]]).hexdigest()
        result.append((f"__hvb_{key}", [key, kind, op, children, digest]))
    return result


def observe(plan, numbers):
    """Drop all other caller locals at the private watcher, including their names."""
    return [[*node, hashlib.sha256(_json(numbers[name]).encode("ascii")).hexdigest()
             if name in numbers else None] for name, node in plan]


def _key(value):
    return type(value) is int and 1 <= value <= 0xffffffff


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def valid_observation(records, *, chains=False):
    if not isinstance(records, list) or len(records) > _MAX_NODES:
        return False
    seen = set()
    for row in records:
        if not isinstance(row, list) or len(row) != 6:
            return False
        key, kind, op, children, definition, value = row
        if (not _key(key) or key in seen or not isinstance(children, list)
                or not all(map(_key, children)) or (value is not None and not _digest(value))
                or (definition is not None and not _digest(definition))
                or (kind == "param") != (definition is None)):
            return False
        if kind in ("binary", "unary"):
            if (not isinstance(op, str) or not supported(kind, op)
                    or len(children) != (2 if kind == "binary" else 1)):
                return False
        elif op is not None or children:
            return False
        elif kind not in ("param", "int", "real", "opaque") and not (chains and kind == "call"):
            return False
        seen.add(key)
    return True


def validate_table(report):
    """One stable list of [node, definition] pairs per site visited as a helper."""
    table, sites = report.get("calculation_table"), report["caller_table"]
    if not isinstance(table, list) or len(table) != len(sites):
        raise ValueError("Invalid calculation table")
    helpers = {code for path in report["caller_paths"] for code in path[:-1]}
    for code, (nodes, site) in enumerate(zip(table, sites), 1):
        if (not isinstance(nodes, list) or len(nodes) > _MAX_NODES
                or (nodes and (code not in helpers or "line" in site["site"]))):
            raise ValueError("Invalid arithmetic caller")
        seen = {}
        for item in nodes:
            if (not isinstance(item, list) or len(item) != 2 or not _key(item[0])
                    or item[0] in seen or (item[1] is not None and not _digest(item[1]))):
                raise ValueError("Invalid arithmetic node")
            seen[item[0]] = item[1]
        if nodes and not any(key in seen and digest is not None for key, digest in site["inputs"]):
            raise ValueError("Missing arithmetic root")
        if any(key in seen and seen[key] != digest for key, digest in site["inputs"]):
            raise ValueError("Inconsistent arithmetic producer")


def _decode(encoded, size):
    if not isinstance(encoded, str) or len(encoded) != 4 * ((size + 2) // 3):
        raise ValueError("Incomplete arithmetic evidence")
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) != size or base64.b64encode(raw).decode("ascii") != encoded:
        raise ValueError("Invalid arithmetic evidence")
    return raw


def widths(report):
    table = report["calculation_table"]
    # Code zero is a missing caller. The outermost site has no suspended
    # intermediate expression to follow at this depth.
    return [0] + [sum(len(table[code - 1]) for code in path[:-1]) for path in report["caller_paths"]]


def _word(row):
    # The v4 column always uses four bytes. In v5 the pool size determines
    # the width without an additional header, including on empty frames.
    return _SHORT if "returns" in row and row["number_count"] <= 65535 else _INDEX


def validate_frame(widths, row, codes, extra=0):
    count = row["number_count"]
    if type(count) is not int or not 0 <= count <= _MAX_NUMBERS:
        raise ValueError("Invalid arithmetic fingerprint count")
    size = extra + sum(widths[code] for code, in struct.iter_unpack("!H", codes))
    word = _word(row)
    raw = _decode(row["arithmetic"], size * word.size)
    pool = _decode(row["numbers"], count * _WIDTH)
    last = 0
    for code, in word.iter_unpack(raw):
        if code > last + 1 or code > count:
            raise ValueError("Invalid arithmetic fingerprint index")
        last = max(last, code)
    if last != count or len({pool[i:i + _WIDTH] for i in range(0, len(pool), _WIDTH)}) != count:
        raise ValueError("Unused or duplicate arithmetic fingerprint")
    return raw


def payload(group):
    """V6 shares each completed root with its observed call in the parent."""
    for item in group:
        if "children" in item:
            yield item["nodes"][1:]
            yield from payload(item["children"])
        else:
            yield item["nodes"]


class Recording:
    """Pool numeric fingerprints per frame. Code zero means no scalar was visible."""

    def __init__(self, groups=None):
        self.groups = groups
        self.table = {}
        self.size = len(',"calculation_table":[]')

    def start(self):
        self.index = {}
        self.codes = bytearray()
        self.returns = bytearray()
        self.word = _SHORT if self.groups else _INDEX

    def _numbers(self, records):
        for *_, digest in records:
            index = 0
            if digest is not None:
                index = self.index.setdefault(digest, len(self.index) + 1)
                if index > _MAX_NUMBERS:
                    raise ValueError("More than 262144 arithmetic fingerprints in one frame")
            if index > 65535 and self.word is _SHORT:
                # Promote once, before appending the first four-byte index.
                wide = bytearray(len(self.codes) * 2)
                wide[2::4], wide[3::4] = self.codes[::2], self.codes[1::2]
                self.codes, self.word = wide, _INDEX
            self.codes.extend(self.word.pack(index))

    def append(self, path, observations, remaining, returned=None):
        for i, (code, records) in enumerate(zip(path, observations)):
            nodes = [[row[0], row[4]] for row in records]
            if code not in self.table:
                self.size += len(_json(nodes)) - 2  # Empty rows are counted in the site dictionary.
                self.table[code] = nodes
            elif self.table[code] != nodes:
                raise ValueError("Arithmetic source changed within one revision")
            self._numbers(records)
            if self.groups:
                self.groups.append(self.returns, code, returned[i])
                for nodes in payload(returned[i]):
                    self._numbers(nodes)
        if self.pending() > remaining:
            raise ValueError("Arithmetic reference exceeds 64 MiB")

    def pending(self):
        extra = self.groups.size + 4 * ((len(self.returns) + 2) // 3) if self.groups else 0
        return self.size + extra + 4 * ((len(self.codes) + len(self.index) * _WIDTH + 2) // 3)

    def finish(self, row):
        if self.groups:
            row["returns"] = base64.b64encode(self.returns).decode("ascii")
        pool = b"".join(bytes.fromhex(key) for key in self.index)
        row.update(arithmetic=base64.b64encode(self.codes).decode("ascii"),
                   numbers=base64.b64encode(pool).decode("ascii"), number_count=len(self.index))


class Replay:
    """Look up operands on retained differences only, by frame, hit and activation."""

    def __init__(self, report):
        self.table = report["calculation_table"]
        self.widths = widths(report)
        self.groups = report.get("return_table")
        if self.groups is not None:
            self.slots = [0] + [len(path) - 1 for path in report["caller_paths"]]
            self.extra = [0] + [sum(map(len, payload(group))) for _, group in self.groups]

    def start(self, row, codes):
        self.word = _word(row)
        self.pool = base64.b64decode(row["numbers"])
        self.codes = base64.b64decode(row["arithmetic"])
        self.offsets = []
        offset = 0
        if self.groups is not None:
            self.returns = base64.b64decode(row["returns"])
            self.positions = []
            pos = 0
        for code, in struct.iter_unpack("!H", codes):
            self.offsets.append(offset)
            offset += self.widths[code] * self.word.size
            if self.groups is not None:
                self.positions.append(pos)
                for _ in range(self.slots[code]):
                    index, = struct.unpack_from("!H", self.returns, pos)
                    pos += 2
                    offset += self.extra[index] * self.word.size

    def read(self, hit, path):
        offset = self.offsets[hit - 1]
        if self.groups is not None:
            pos = self.positions[hit - 1]

        def numbers(nodes):
            nonlocal offset
            old = {}
            for key, digest in nodes:
                index, = self.word.unpack_from(self.codes, offset)
                offset += self.word.size
                end = index * _WIDTH
                old[key] = (digest, self.pool[end - _WIDTH:end].hex() if index else None)
            return old

        def completions(group, parent):
            results = {}
            for item in group:
                nodes = item["nodes"]
                if "children" in item:
                    root, definition = nodes[0]
                    old = numbers(nodes[1:])
                    old[root] = (definition, parent[item["call"]][1])
                    children = completions(item["children"], old)
                else:
                    old, children = numbers(nodes), {}
                results[item["call"]] = (item, old, children)
            return results

        frames, returned = [], []
        for code in path[:-1]:
            frames.append(numbers(self.table[code - 1]))
            if self.groups is not None:
                index, = struct.unpack_from("!H", self.returns, pos)
                pos += 2
                group = self.groups[index - 1][1] if index else ()
                returned.append(completions(group, frames[-1]))
        return frames, returned


def changes(root, old, records, expected, *, calls=(), returned=False):
    """Follow changed, observed operands through unchanged arithmetic instructions."""
    current = {node[0]: node for node in records}
    if (root not in old or root not in current or old[root][1] is None
            or current[root][5] is None):
        return [], "operand_unavailable"
    if (old[root][1], current[root][5]) != expected:
        return [], "value_mismatch"
    if returned and (old[root][0] != current[root][4] or current[root][1] in ("param", "call")):
        _, op, operator, _, definition, _ = current[root]
        item = dict(id=root, op=op, path=[root],
                    kind="definition_changed" if old[root][0] != definition else "value_changed")
        if operator is not None:
            item["operator"] = operator
        return [(item, expected)], None
    if old[root][0] != current[root][4] or not current[root][3]:
        return [], "unsupported_operation"
    queue = deque([[root]])
    seen = {root}
    result = []
    stop = None
    while queue:
        path = queue.popleft()
        node = current[path[0]]
        changed = False
        for key in node[3]:
            if key not in old or key not in current or old[key][1] is None or current[key][5] is None:
                stop = "operand_unavailable"
                continue
            _, op, operator, inputs, definition, value = current[key]
            previous, before = old[key]
            if before == value:
                continue
            changed = True
            if key in seen:
                continue
            seen.add(key)
            route = [key, *path]
            if previous == definition and inputs:
                queue.append(route)
                continue
            if op == "opaque" and key in calls:
                op = "call"
            if previous == definition and op not in ("param", "call"):
                stop = "unsupported_operation"
                continue
            item = dict(id=key, op=op, path=route,
                        kind="definition_changed" if previous != definition else "value_changed")
            if operator is not None:
                item["operator"] = operator
            result.append((item, (before, value)))
        if not changed and not stop:
            stop = "operand_unavailable"
    return result, stop
