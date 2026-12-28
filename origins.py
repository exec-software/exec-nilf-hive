"""Opt-in Python call sites for Hivemind graph nodes. No source text or locals."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sys
from types import MappingProxyType


_ACTIVE = ContextVar("hive_origins", default=None)
_SCHEMA = "nil.origins.v1"
_MAX_SIZE = 16 * 1024 * 1024
_MAX_DEPTH = 8
_SDK_MODULES = {__package__ + "." + name for name in ("author", "graph", "writer", "origins")}


def _filename(name):
    return (isinstance(name, str) and name.isprintable() and not any(c in name for c in ("\\", ":"))
            and all(part not in ("", ".", "..") for part in name.split("/")))


def _location(item):
    path, line, helper = item
    return {"path": path, "line": line, "helper": helper}


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate origin map key")
    return obj


@dataclass(frozen=True)
class OriginMap:
    """Generator locations bound to the exact bytes of one HVB snapshot."""

    digest: str
    _entries: MappingProxyType

    def locate(self, function, node_id):
        """Return the innermost host location and enclosing helpers, if recorded."""
        if not isinstance(function, str) or type(node_id) is not int or node_id < 1:
            raise ValueError("expected a function and a positive graph node ID")
        stack = self._entries.get((function, node_id))
        if stack:
            return {**_location(stack[0]), "via": [_location(item) for item in stack[1:]]}
        return None

    def find(self, path, line, *, function=None, helper=None, callers=False, skip=0, limit=32):
        """Page through IDs produced at a project-relative location."""
        if (not _filename(path) or type(line) is not int or line < 1
                or (function is not None and not isinstance(function, str))
                or (helper is not None and not isinstance(helper, str))
                or type(callers) is not bool or type(limit) is not int or limit < 0
                or type(skip) is not int or skip < 0):
            raise ValueError("expected a relative path, positive line and valid page options")
        total, nodes = 0, []
        for (name, key), stack in self._entries.items():
            if function is not None and name != function:
                continue
            if any(item[:2] == (path, line) and (helper is None or item[2] == helper)
                   for item in (stack if callers else stack[:1])):
                if total >= skip and len(nodes) < limit:
                    nodes.append({"function": name, "id": key})
                total += 1
        return {"nodes": nodes, "total": total, "truncated": skip + len(nodes) < total}

    def save(self, path):
        """Write a new private sidecar. Repeated call stacks share a table entry."""
        stacks, functions = {}, {}
        for (name, key), stack in self._entries.items():
            index = stacks.setdefault(stack, len(stacks))
            functions.setdefault(name, []).append([key, index])
        obj = dict(schema=_SCHEMA, sha256=self.digest, stacks=list(stacks), functions=functions)
        data = json.dumps(obj, separators=(",", ":")).encode() + b"\n"
        if len(data) > _MAX_SIZE:
            raise ValueError("origin map exceeds 16 MiB")
        with open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
            stream.write(data)

    @classmethod
    def load(cls, path, source):
        """Read a sidecar without reading or executing any referenced Python files."""
        from .editor import Source
        if not isinstance(source, Source):
            raise TypeError("expected a Source")
        with open(path, "rb") as stream:
            raw = stream.read(_MAX_SIZE + 1)
        if len(raw) > _MAX_SIZE:
            raise ValueError("origin map exceeds 16 MiB")
        try:
            obj = json.loads(raw, object_pairs_hook=_unique)
        except RecursionError as error:
            raise ValueError("invalid origin map nesting") from error
        if (not isinstance(obj, dict) or obj.get("schema") != _SCHEMA
                or not isinstance(obj.get("functions"), dict)
                or not isinstance(obj.get("stacks"), list)):
            raise ValueError("invalid origin map")
        digest = hashlib.sha256(bytes(source)).hexdigest()
        if obj.get("sha256") != digest:
            raise ValueError("origin map does not match this graph snapshot")
        stacks = []
        for stack in obj["stacks"]:
            if not isinstance(stack, list) or not 1 <= len(stack) <= _MAX_DEPTH:
                raise ValueError("invalid generator stack")
            for frame in stack:
                if (not isinstance(frame, list) or len(frame) != 3 or not _filename(frame[0])
                        or type(frame[1]) is not int or frame[1] <= 0
                        or not isinstance(frame[2], str) or not frame[2] or not frame[2].isprintable()):
                    raise ValueError("invalid generator location")
            stacks.append(tuple(map(tuple, stack)))
        entries = {}
        for name, rows in obj["functions"].items():
            graph = source._graph(name)
            if not isinstance(rows, list):
                raise ValueError("invalid origin map rows")
            for row in rows:
                if (not isinstance(row, list) or len(row) != 2
                        or type(row[0]) is not int or row[0] not in graph or (name, row[0]) in entries
                        or type(row[1]) is not int or not 0 <= row[1] < len(stacks)):
                    raise ValueError("invalid origin map node")
                entries[name, row[0]] = stacks[row[1]]
        return cls(digest, MappingProxyType(entries))


class trace_origins:
    """Trace trusted builders under root, then bind their declarations to a Source."""

    def __init__(self, *, root, depth=4):
        if type(depth) is not int or not 1 <= depth <= _MAX_DEPTH:
            raise ValueError("origin depth must be between 1 and 8")
        self._root = Path(root).resolve(strict=True)
        if not self._root.is_dir():
            raise ValueError("expected a project directory")
        self._depth = depth
        self._marker = None
        self._paths = {}
        self._declarations = {}
        self._token = None

    def __enter__(self):
        if hasattr(self, "_boundary"):
            raise RuntimeError("origin trace can only be entered once")
        self._boundary = id(sys._getframe(1))
        self._marker = object()
        self._token = _ACTIVE.set(self)
        return self

    def __exit__(self, *_):
        _ACTIVE.reset(self._token)
        self._marker = None
        self._token = None

    def _path(self, file):
        if file not in self._paths:
            path = None
            if file and not file.startswith("<"):
                try:
                    path = Path(file).resolve().relative_to(self._root).as_posix()
                except (OSError, RuntimeError, ValueError):
                    pass
            self._paths[file] = path if _filename(path) else None
        return self._paths[file]

    def _stack(self):
        frame = sys._getframe(2)
        stack = []
        try:
            while frame is not None and len(stack) < self._depth:
                code = frame.f_code
                module = frame.f_globals.get("__name__", "")
                # Stop at the builder invocation. An implicit trailing ret
                # has no host call site and must not point at its decorator.
                if module == __package__ + ".author" and code.co_name in ("_trace", "trace"):
                    break
                if module not in _SDK_MODULES:
                    path = self._path(code.co_filename)
                    if path and frame.f_lineno:
                        stack.append((path, frame.f_lineno, code.co_name))
                if id(frame) == self._boundary:
                    break
                frame = frame.f_back
        finally:
            del frame
        return tuple(stack)

    def _register(self, data, locations):
        key = hashlib.sha256(data).digest()
        if self._declarations.setdefault(key, locations.copy()) != locations:
            self._declarations[key] = None  # Same bytes authored in two places.

    def bind(self, source, *, functions=None):
        """Match full declarations, including signatures, before associating IDs."""
        from .editor import Source, _function_name, _string
        if not isinstance(source, Source) or isinstance(functions, (str, bytes)):
            raise TypeError("expected a Source and optional sequence of function names")
        names = (set(functions) if functions is not None else
                 {name for name, count in source.functions() if count})
        for name in names:
            if not source._graph(name):
                raise ValueError(f"expected graph nodes in {name!r}")
        data = bytes(source)
        entries = {}
        for n in source._nodes:
            if n["name"] == "function_decl":
                name = _function_name(data, n)
            elif n["name"] == "test_block":
                name = "test:" + _string(data, n["offset"] + 1)
            else:
                continue
            if name not in names:
                continue
            key = hashlib.sha256(data[n["offset"]:n["end"]]).digest()
            if key not in self._declarations:
                raise ValueError(f"untraced or changed graph {name!r}")
            locations = self._declarations[key]
            if locations is None:
                raise ValueError(f"ambiguous generator locations for {name!r}")
            for node_id in source._graph(name):
                if node_id in locations:
                    entries[name, node_id] = locations[node_id]
            names.remove(name)
        if names:
            raise ValueError("missing graph declarations")
        return OriginMap(hashlib.sha256(data).hexdigest(), MappingProxyType(entries))
