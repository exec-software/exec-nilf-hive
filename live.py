"""Watch a NIL source unit and apply checked edits in its running VM.

    python3 -m hive.live main.hvb --probe main 8 -- --live
    python3 -m hive.live main.ny -I lib --source math.matrix --line 12

The live session is a foreground development command. VM stdout and stdin
belong to the application. Compact JSON events go to stderr and optionally
to a new --events file. Ctrl-C closes the private channel.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack

from . import _rerun
from .profile import _Frame, _Sources, rank
from .editor import Rejected, Source, _sdk_root
from .session import MAX_CALLER_DEPTH, MAX_RETURN_DEPTH, _confirmed_depth, _confirmed_option, _valid_chain

_LIMIT = 128 * 1024 * 1024
_VM_EVENT_LIMIT = 512 * 1024


class Changed(Exception):
    """Source changed while the compiler was reading dependencies."""


def _problem(error):
    info = {"message": str(error)[:4096]}
    if isinstance(error, Rejected):
        info["diagnostics"] = error.diagnostics
    return info


def _stat(path):
    try:
        s = path.stat()
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
    except OSError:
        return None


def _digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class _Project:
    def __init__(self, args, folder, buffer_fd=None):
        home = _sdk_root()
        tools = home / "build/bin" if (home / "build/bin").is_dir() else home
        self.compiler = args.compiler or tools / "nilcompiler"
        self.interpreter = args.interpreter or tools / "nilinterpreter"
        self.assembler = args.assembler or tools / "nilassembler"
        self.buffer_fd = buffer_fd
        self.entry = args.entry.resolve(strict=buffer_fd is None)
        stdlib = home / "nilstd"
        if (stdlib / "src").is_dir():
            stdlib = stdlib / "src"
        self.stdlib = stdlib
        roots = [p.resolve() for p in args.includes] + [self.entry.parent]
        if stdlib.is_dir():
            roots.append(stdlib)
        self.includes = list(dict.fromkeys(roots))
        self.options = [item for path in self.includes for item in ("-I", str(path))]
        self.location = ((args.source or self.entry).resolve(),
                         tuple(args.probe) if args.probe else None, args.line)
        self.args = args
        self.production = getattr(args, "production", False)
        self.target = folder / "program.nil"
        self.watched = {self.entry}
        self.states = {}
        self.retry_dirs = set()
        self.incomplete = False
        self.analyzed = {}
        self.sleep = args.debounce_ms / 1000

    def snapshot(self):
        return {p: _stat(p) for p in self.watched | self.retry_dirs}

    def diagnostics(self, report, deps):
        # Keep byte spans machine-readable even when a binary fragment cannot
        # be decoded. Attach graph IDs only for the exact revision analyzed.
        graphs = {}
        for item in report.get("diagnostics", ())[:8]:
            d = {k: v[:1024] if isinstance(v, str) else v for k, v in item.items()
                 if k in ("code", "severity", "message", "path", "start", "length", "hint")}
            path = Path(item.get("path") or "")
            if path.suffix.lower() == ".hvb" and path in deps:
                try:
                    if path not in graphs:
                        graphs[path] = None
                        src = Source(path, compiler=self.compiler, assembler=self.assembler)
                        if hashlib.sha256(bytes(src)).hexdigest() == deps[path]:
                            graphs[path] = src
                    if graphs[path]:
                        node = graphs[path].locate(d.get("start"))
                        if node:
                            d.update(function=node["function"], node=node["node"])
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            elif path in deps and path.suffix.lower() in (".ny", ".matrix", ".mat"):
                # Derive a human-facing line from the same byte revision.
                # Keep the compiler's start and length intact for tools.
                try:
                    offset = d.get("start")
                    if type(offset) is int and path.stat().st_size <= 4 * 1024 * 1024:
                        data = path.read_bytes()
                        if 0 <= offset <= len(data) and hashlib.sha256(data).hexdigest() == deps[path]:
                            d["line"] = data.count(b"\n", 0, offset) + 1
                except OSError:
                    pass
            yield d

    def bind(self, location, deps):
        source, probe, requested_line = location
        path, line, focus = b"", 0, None
        if probe or requested_line:
            if source not in deps:
                raise ValueError("probe source is outside this program")
            path = os.fsencode(source)
            if probe:
                graph = Source(source, compiler=self.compiler, assembler=self.assembler)
                if hashlib.sha256(bytes(graph)).hexdigest() != deps[source]:
                    raise Changed
                fn, key = probe
                key = int(key)
                line = graph.node(fn, key)["offset"] + 1
                focus = (graph.slice(fn, key, limit=self.args.probe_limit, effects=self.args.effects),
                         graph.parameters(fn))
            else:
                line = requested_line
            if len(path) > 16384 or not 0 < line <= 0x7fffffff:
                raise ValueError("invalid probe path or source position")
        return path, line, focus

    def rerun(self, request, active, bound):
        # Only the watcher resolves positions. The controller cannot supply
        # an executable, a VM PC, or a file outside the analyzed program.
        if self.snapshot() != self.states:
            raise Changed
        source, _, _ = self.location
        if request.source:
            source = Path(os.path.abspath(request.source))
        if request.probe is _rerun.KEEP and not request.line:
            location = self.location
            path, line, focus = bound
        else:
            location = (source, None if request.line else request.probe, request.line)
            path, line, focus = self.bind(location, active)
        if self.snapshot() != self.states:
            raise Changed
        opcode = 0xfffffffd if request.state else 0xffffffff
        packet = struct.pack("!III", opcode, len(path), line) + path + request.arguments + request.state
        return packet, location, (path, line, focus)

    def _analyze(self):
        report = subprocess.run([self.compiler, "--analyze", *self.options, self.entry],
                                capture_output=True, timeout=90)
        if not report.stdout:
            raise ValueError(report.stderr.decode("utf-8", "replace")[:4096])
        data = json.loads(report.stdout)
        deps = {Path(d["path"]): d["digest"] for d in data.get("dependencies", ())}
        self.analyzed = deps
        self.watched.update(deps)
        self.incomplete = not data["dependenciesComplete"]
        if report.returncode or not data["success"] or not data["dependenciesComplete"]:
            diagnostics = list(self.diagnostics(data, deps))
            if diagnostics:
                raise Rejected(diagnostics)
            raise ValueError("incomplete source dependency information")
        if self.entry not in deps:
            raise ValueError("analysis omitted the entry source")
        return deps

    def _production_dependencies(self, raw):
        # A compiler that did not supply a complete receipt cannot authorize
        # publication, even if it left an image in the staging directory.
        if not raw or len(raw) > 8 * 1024 * 1024 + 2:
            raise ValueError("missing or oversized compiler dependency report")
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("schema") != "nil.dependencies.v1"
                or data.get("dependenciesComplete") is not True
                or not isinstance(data.get("dependencies"), list)
                or not 1 <= len(data["dependencies"]) <= 4096):
            raise ValueError("incomplete compiler dependency report")
        deps = {}
        for item in data["dependencies"]:
            if not isinstance(item, dict):
                raise ValueError("invalid compiler dependency")
            name, digest = item.get("path"), item.get("digest")
            if (not isinstance(name, str) or not os.path.isabs(name) or "\0" in name
                    or not isinstance(digest, str) or len(digest) != 64
                    or any(c not in "0123456789abcdef" for c in digest)):
                raise ValueError("invalid compiler dependency")
            path = Path(name)
            if path in deps:
                raise ValueError("duplicate compiler dependency")
            deps[path] = digest
        if self.entry not in deps:
            raise ValueError("compiler omitted the entry source")
        return deps

    def packet(self, first=False):
        self.incomplete = False
        self.analyzed = {}
        options = self.options
        if self.production:
            options = ["--dependency-report", *options]
        else:
            deps = self._analyze()
            path, line, focus = self.bind(self.location, deps)
        result = subprocess.run([self.compiler, "--quiet", "--no-bundle", "--debug-info",
                                 "--emit-binary-nil", *options, self.entry, "-o", self.target],
                                capture_output=True, timeout=120)
        if result.returncode:
            if self.production:
                # Recover structured diagnostics and watches for broken imports.
                # A successful analysis still cannot substitute for a failed build.
                self._analyze()
            raise ValueError((result.stderr or result.stdout).decode("utf-8", "replace")[:4096])
        if self.production:
            deps = self._production_dependencies(result.stdout)
            self.analyzed = deps
            self.watched.update(deps)
        if self.target.stat().st_size > _LIMIT:
            raise ValueError("live image exceeds 128 MiB")
        payload = b"" if first else self.target.read_bytes()
        self.watched = set(deps)
        self.retry_dirs.clear()
        before = self.snapshot()
        if any(_digest(p) != digest for p, digest in deps.items()) or before != self.snapshot():
            raise Changed
        if self.production:
            path, line, focus = self.bind(self.location, deps)
            if before != self.snapshot():
                raise Changed
        if self.args.profile:
            # Resolve graph bytes while we hold the checked revision. A user
            # can start editing the next version before this one finishes.
            sources = _Sources(self.entry, self.assembler, self.stdlib, None, digests=deps,
                               keep_graphs=self.args.probe_caller)
            for source in deps:
                if source.suffix.lower() == ".hvb":
                    sources.location(str(source), 0)
            if sources.unresolved and before != self.snapshot():
                raise Changed
            self.profile_sources = sources
        self.states = before
        self.digests = deps
        return struct.pack("!III", len(payload), len(path), line) + path + payload, (path, line, focus)


def _location_bytes(site):
    if site is None:
        return 0
    if (not isinstance(site, dict) or set(site) != {"file", "line"}
            or not isinstance(site["file"], str) or not os.path.isabs(site["file"])
            or "\0" in site["file"]
            or type(site["line"]) is not int
            or not 1 <= site["line"] <= 0x7fffffff):
        raise ValueError("invalid interpreter probe caller")
    return len(site["file"].encode())


def _caller(site, sources):
    """Resolve only locations from the accepted build's checked dependencies."""
    if site is None:
        return None
    path = Path(site["file"])
    if path not in sources.digests:
        return None
    location = sources.location(site["file"], site["line"])
    name = os.path.relpath(path, sources.root)
    if path.suffix.lower() in (".ny", ".matrix", ".mat"):
        return dict(file=name, line=site["line"])
    if (location["op"] in ("call", "invoke") and location["line"] == site["line"]
            and sources.graph_digests.get(location["file"]) == sources.digests[path]
            and len(sources.graphs[site["file"]]._functions.get(location["function"], ())) == 1):
        return dict(file=name, function=location["function"], id=location["id"])
    return None


def _vm_lines(buf):
    """Apply the byte limit to each record, even across coalesced reads."""
    while True:
        end = buf.find(b"\n")
        if end > _VM_EVENT_LIMIT or (end < 0 and len(buf) > _VM_EVENT_LIMIT):
            raise RuntimeError("oversized VM event")
        if end < 0:
            return
        line = buf[:end]
        del buf[:end + 1]
        yield line


def _take_numbers(event, raw):
    """Consume the VM-only bindings, including any unresolved suffix."""
    numbers = event.pop("caller_numbers", None)
    if not isinstance(numbers, list) or len(numbers) != len(raw) - 1:
        raise ValueError("invalid intermediate caller count")
    for location, row in zip(raw, numbers):
        if (not isinstance(row, dict) or len(row) > 64
                or (row and not location["file"].endswith(".hvb"))):
            raise ValueError("invalid intermediate caller bindings")
        for name, value in row.items():
            if (not isinstance(name, str) or "\0" in name or not 1 <= len(name.encode()) <= 128
                    or not (type(value) is int and -(1 << 63) <= value < 1 << 63
                            or type(value) is float and math.isfinite(value))):
                raise ValueError("invalid intermediate caller number")
    return numbers


def _resolve_callers(event, sources, depth, sent, plans=None, *, return_depth=1):
    """Resolve a contiguous prefix and send each graph binding once per run."""
    raw = [event["caller"], *event.get("ancestors", ())]
    # Validate even the suffix that may be discarded at an unsupported frame.
    if sum(map(_location_bytes, raw)) > 16384:
        raise ValueError("interpreter probe caller paths exceed 16 KiB")
    if plans is not None:
        numbers = _take_numbers(event, raw)
    event["caller"] = None
    if depth > 1:
        event["ancestors"] = []
    for i, location in enumerate(raw):
        if location is None:
            break
        key = (location["file"], location["line"])
        # Reuse the accepted location for every activation of this call.
        # The cache is discarded at each revision and rerun boundary.
        fresh = key not in sent
        if fresh:
            site = _caller(location, sources)
            if site is None:
                break
            sent[key] = site
        else:
            site = sent[key]
        if i:
            event["ancestors"].append(site)
        else:
            event["caller"] = site
        if fresh and "id" in site:
            from .causes import argument_sources
            inputs = argument_sources(sources.graphs[location["file"]], site)
            if i:
                event.setdefault("_ancestor_inputs", {})[str(i - 1)] = inputs
            else:
                event["_caller_inputs"] = inputs
    if plans is not None:
        from .arithmetic import observe, plan
        # Only intermediate sites have both a computation and a verified
        # outer caller. Cache graph structure, never the activation's values.
        rows = event["_arithmetic"] = []
        sites = [event["caller"], *event["ancestors"]]
        for location, site, values in zip(raw, sites[:-1], numbers):
            if "id" not in site:
                rows.append([])
                continue
            key = (location["file"], location["line"])
            if key not in plans:
                plans[key] = plan(sources.graphs[location["file"]], site, completed="caller_returns" in event,
                                  chains=return_depth > 1)
            rows.append(observe(plans[key], values))
        if "caller_returns" in event:
            from .returns import resolve
            event["_returns"] = resolve(event.pop("caller_returns"), raw, sites, numbers, sources, plans,
                                        depth=return_depth)


def _focused(event, focus):
    if focus is None:
        return
    graph, parameters = focus
    clipped = event.pop("truncated", False)
    event.update(graph)
    if clipped:
        event["locals_truncated"] = True
    bindings = event.pop("locals")
    values = {}
    for key, op, *_ in graph["nodes"]:
        name = parameters[key - 1] if op == "param" else f"__hvb_{key}"
        if key != graph["root"] and name in bindings:
            values[str(key)] = bindings[name]
    event["values"] = values


class _Builds:
    """Debounce saves and retain the last *accepted* source map until VM acknowledgement."""

    def __init__(self, project, emit):
        self.project, self.emit = project, emit
        self.before = self.pending = self.retry_at = self.problem = None
        self.backoff = 0.5
        self.active = {}
        self.failed_sources = {}
        self.meta = {}
        self.started = None
        self.retry_at_return = False

    def observe(self, event):
        kind = event["event"]
        if kind in ("applied", "ready", "rejected"):
            event.update(self.meta)
            self.retry_at_return = False
            if kind == "rejected":
                self.problem = event
                self.retry_at_return = "active continuation" in event.get("message", "")
            else:
                self.active = self.project.digests
                self.started = time.monotonic()
        elif kind == "rerun":
            self.started = time.monotonic()
            event["compile_ms"] = 0
        elif kind == "waiting":
            if self.started is not None:
                event["elapsed_ms"] = round((time.monotonic() - self.started) * 1000)
            if "exitCode" in event and self.retry_at_return:
                self.project.states = {}  # Fresh entry locals allow a retry.
                self.retry_at_return = False
        elif kind == "probe":
            event["source"] = str(self.project.location[0])

    def poll(self, generation, pid, *, initial=False):
        fd = self.project.buffer_fd
        if fd is None:
            return self._poll(generation, pid, initial)
        # The buffer holds the exclusive lock while publishing a batch.
        # Never block the event loop or analyze a partial source revision.
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            return self._poll(generation, pid, initial)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)

    def _poll(self, generation, pid, initial):
        p = self.project
        now = p.snapshot()
        t = time.monotonic()
        retry = self.retry_at is not None and t >= self.retry_at
        if now == p.states:
            self.pending = self.before = None
            if not retry:
                return
        elif p.buffer_fd is not None:
            # Private batches are already complete when the lock becomes
            # available. The ordinary editor debounce adds no safety here.
            self.backoff = 0.5
        elif not initial and self.before != now:
            self.before, self.pending = now, t + p.sleep
            self.backoff = 0.5
            return
        elif not initial and t < self.pending:
            return

        self.pending = self.before = self.retry_at = None
        self.retry_at_return = False
        try:
            # Some editors atomically rewrite a file on every save. An
            # unchanged source must not advance application state a second time.
            # A repair after rejection must still receive a fresh VM receipt,
            # even when it restores exactly the active source bytes.
            if (self.active and self.problem is None and p.states and
                    self.active.keys() == now.keys() and
                    all(_digest(path) == self.active[path] for path in now
                        if now[path] != p.states[path]) and now == p.snapshot()):
                p.states = now
                return
            touched = {str(path) for path in p.watched
                       if self.active and now.get(path) != p.states.get(path)}
            packet = p.packet(first=pid is None)
            changed = sorted(str(path) for path in self.active.keys() | p.digests.keys()
                             if self.active.get(path) != p.digests.get(path)) if self.active else []
            self.meta = {
                "compile_ms": round((time.monotonic() - t) * 1000),
                "image_bytes": p.target.stat().st_size,
                "changes": changed[:64],
                # A repair can restore exactly the last accepted bytes, so
                # also acknowledge observed saves with no net source diff.
                "digests": {name: p.digests.get(Path(name))
                            for name in sorted(touched.union(changed))[:64]},
            }
            if p.production:
                self.meta["production"] = True
            if len(changed) > 64:
                self.meta["changes_truncated"] = True
            if p.buffer_fd is not None:
                self.meta["digests"] = {str(path): digest for path, digest in p.digests.items()}
                # Leave the other half of the SDK event budget for the VM.
                # Reject before sending the image instead of truncating a receipt.
                if len(json.dumps(self.meta, ensure_ascii=True, separators=(",", ":"))) > _VM_EVENT_LIMIT:
                    raise ValueError("buffered dependency receipt exceeds 512 KiB")
            self.problem = None
            self.failed_sources = {}
            return packet
        except Changed:
            p.states = {}
        except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as error:
            if pid is None and (not p.args.wait_for_fix or
                                not isinstance(error, (ValueError, KeyError))):
                raise
            # A file can be replaced between analysis and looking up its
            # graph ID. Discard diagnostics for the superseded snapshot.
            p.retry_dirs = ({path.parent for path in p.watched} | set(p.includes)
                            if p.incomplete else set())
            p.states = p.snapshot()
            if any(p.states.get(path) != state for path, state in now.items()
                   if path in p.watched):
                p.states = {}
                return
            if p.incomplete:
                self.retry_at = time.monotonic() + self.backoff
                self.backoff = min(self.backoff * 2, 10)
            problem = _problem(error)
            # Directory metadata changes are useful for discovering a new
            # import, but do not imply a new diagnostic for identical bytes.
            if problem != self.problem or p.analyzed != self.failed_sources:
                self.emit(dict(event="rejected", generation=generation, pid=pid,
                               compile_ms=round((time.monotonic() - t) * 1000), **problem))
            self.problem = problem
            self.failed_sources = p.analyzed


def _deliver_profile(frame, event, emit, args):
    if frame is None:
        raise ValueError("unmatched frame profile")
    report = frame.finish(event)
    timed = args.profile != "counts"
    if report.get("timing", True) is not timed:
        raise ValueError("unexpected live profile timing mode")
    if args.events_fd is None:
        # Interactive JSON logs stay small. The SDK receives all measured
        # rows in bounded packets, with a single end-of-frame receipt.
        event["profile"] = rank(report, limit=args.limit)
        return
    rows = report.pop("sites")
    event["profile"] = {**report, "site_count": len(rows)}
    page = []
    size = 0
    for row in rows:
        width = len(json.dumps(row, ensure_ascii=True)) + 1
        if width > _VM_EVENT_LIMIT:
            raise ValueError("oversized profile site")
        if size + width > _VM_EVENT_LIMIT:
            emit(dict(event="profile_rows", **frame.identity, sites=page))
            page, size = [], 0
        page.append(row)
        size += width
    if page:
        emit(dict(event="profile_rows", **frame.identity, sites=page))


class _Stdout:
    """Drain guest output independently of the private event channel."""

    def __init__(self, stream, limit):
        self.stream = stream
        os.set_blocking(stream.fileno(), False)
        self.limit = limit
        self.prefix = bytearray()
        self.size = 0
        self.start = None

    def read(self, count=65536):
        chunk = self.stream.read(count)
        if chunk == b"":
            self.stream.close()
        if not chunk:
            return 0
        self.size += len(chunk)
        if len(self.prefix) < self.limit:
            self.prefix.extend(chunk[:self.limit - len(self.prefix)])
        return len(chunk)

    def observe(self, event):
        kind = event["event"]
        if kind == "ready":
            event["stdout_limit"] = self.limit
        if kind in ("ready", "applied", "rerun") and self.start is None:
            # A running, non-cooperative program can accept an edit before
            # it returns. Preserve the full interval between two boundaries.
            self.start = (event["generation"], event.get("run", 1))
        if kind != "waiting":
            return

        # The VM flushes before parking. Drain exactly the queued bytes,
        # even if select reported only the socket. A background writer
        # cannot keep us here indefinitely by continuously refilling it.
        if not self.stream.closed:
            import fcntl
            import termios
            raw = fcntl.ioctl(self.stream.fileno(), termios.FIONREAD, struct.pack("i", 0))
            left, = struct.unpack("i", raw)
            while left > 0:
                count = self.read(min(left, 65536))
                if not count:
                    raise RuntimeError("incomplete guest stdout at a live boundary")
                left -= count
        event["_stdout_hex"] = self.prefix.hex()
        event["stdout_bytes"] = self.size
        if self.start and self.start[0] != event["generation"]:
            event["stdout_from"] = dict(generation=self.start[0], run=self.start[1])
        self.start = None
        self.prefix.clear()
        self.size = 0

    def finish(self, vm, deadline):
        # Guest cleanup can itself print more than a pipe holds. There is
        # no completed frame for those bytes, but the VM must be able to exit.
        while not self.stream.closed and vm.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if select.select([self.stream], [], [], min(remaining, 0.05))[0]:
                self.read()
        self.stream.close()


def _watch(project, emit, argv, cancelled, requests):
    # Serialize code replacement and reruns. A stale request cannot advance
    # a different generation or accidentally apply the same inputs twice.
    builds = _Builds(project, emit)
    first = True
    while not cancelled():
        result = builds.poll(0, None, initial=first)
        if result:
            initial, bound = result
            break
        first = False
        time.sleep(0.06)
    else:
        emit(dict(event="stopped", generation=0, pid=None, status=0))
        return 0
    parent, child = socket.socketpair()
    with parent, child:
        frame = sources = None
        mode = []
        if project.args.profile:
            mode = ["--live-profile-counts" if project.args.profile == "counts" else "--live-profile"]
        if project.args.probe_stream:
            mode.append("--live-probe-stream")
            if project.args.probe_caller:
                mode.append("--live-probe-caller")
                if project.args.caller_depth > 1:
                    mode.extend(["--live-caller-depth", str(project.args.caller_depth)])
                if project.args.probe_arithmetic:
                    mode.append("--live-probe-arithmetic")
                if project.args.probe_returns:
                    mode.append("--live-probe-returns")
                    if project.args.return_depth > 1:
                        mode.extend(["--live-return-depth", str(project.args.return_depth)])
        elif project.args.probe_hits > 1:
            mode.extend(["--live-probe-hits", str(project.args.probe_hits)])
        limit = project.args.stdout_limit
        vm = subprocess.Popen([project.interpreter, "--no-ai", *mode, "--live-fd",
                               str(child.fileno()), project.target, "--", *argv],
                              stdout=subprocess.PIPE if limit else None, bufsize=0,
                              pass_fds=(child.fileno(),), start_new_session=True)
        child.close()
        buf = bytearray()
        generation = run = 0
        incoming = None
        sent = "startup"
        waiting = live_state = live_ui = False
        cooperative = True
        capture = None
        try:
            if limit:
                capture = _Stdout(vm.stdout, limit)
            parent.sendall(initial)
            parent.setblocking(False)
            packet = None
            next_scan = 0
            while not cancelled():
                sockets = [parent] if requests.peer is None else [parent, requests.peer]
                if capture and not capture.stream.closed:
                    sockets.append(capture.stream)
                reads, writes, _ = select.select(sockets, [parent] if packet else [], [],
                                                 0 if requests.pending else 0.06)
                if capture and capture.stream in reads:
                    capture.read()
                if parent in reads:
                    part = parent.recv(65536)
                    if not part:
                        break
                    buf.extend(part)
                    del part
                    for line in _vm_lines(buf):
                        event = json.loads(line)
                        kind = event["event"]
                        if ("_arithmetic" in event or
                                ("caller_numbers" in event) != (kind == "probe" and project.args.probe_arithmetic)):
                            raise ValueError("unexpected or missing interpreter arithmetic evidence")
                        if ("_returns" in event or
                                ("caller_returns" in event) != (kind == "probe" and project.args.probe_returns)):
                            raise ValueError("unexpected or missing interpreter return evidence")
                        generation = event["generation"]
                        run = event.get("run", 0)
                        if kind in ("profile_chunk", "profile_end"):
                            if frame is None:
                                raise ValueError("unsolicited frame profile")
                            frame.consume(event)
                            continue
                        if kind == "ready":
                            if event.get("probe_stream", False) is not project.args.probe_stream:
                                raise ValueError("interpreter did not confirm the requested probe_stream")
                            if event.get("probe_caller", False) is not project.args.probe_caller:
                                raise ValueError("interpreter did not confirm the requested probe_caller")
                            for name in ("caller_depth", "return_depth"):
                                if not _confirmed_depth(event, getattr(project.args, name), name):
                                    raise ValueError(f"interpreter did not confirm the requested {name}")
                            for name in ("probe_arithmetic", "probe_returns"):
                                if not _confirmed_option(event, name, getattr(project.args, name)):
                                    raise ValueError(f"interpreter did not confirm the requested {name}")
                            hits = event.get("probe_hits", 1)
                            if type(hits) is not int or hits != project.args.probe_hits:
                                raise ValueError("interpreter did not confirm the requested probe_hits")
                            if requests.peer is not None:
                                event["probe_limit"] = project.args.probe_limit
                                if project.args.profile:
                                    # Djinn resolves the entry on the host. The SDK needs
                                    # its directory to rebind relative profile locations.
                                    event["_profile_root"] = str(project.entry.parent)
                            if project.args.profile and event.get("live_profile") is not True:
                                raise ValueError("interpreter does not support live profiling")
                            if project.args.profile == "counts" and event.get("live_timing") is not False:
                                raise ValueError("interpreter does not support counts-only profiling")
                            live_state = event.get("live_state") is True
                            live_ui = event.get("live_ui") is True
                            cooperative = event.get("cooperative") is not False
                        if kind == "rejected" and sent in ("rerun", "state", "ui"):
                            event["event"] = sent + "_rejected"
                            sent = incoming = None
                            emit(event)
                            continue
                        if kind in ("state_snapshot", "ui_result"):
                            if sent != ("state" if kind == "state_snapshot" else "ui"):
                                raise RuntimeError("unexpected live command response")
                            sent = None
                            emit(event)
                            del event, line
                            continue
                        if kind in ("applied", "rerun"):
                            project.location, bound = incoming
                        if kind in ("ready", "applied", "rerun", "rejected"):
                            sent = incoming = None
                        if kind in ("ready", "applied", "rerun"):
                            waiting = False
                            sent_callers = {}
                            plans = {} if project.args.probe_arithmetic else None
                        elif kind == "waiting":
                            waiting = True
                        builds.observe(event)
                        if capture:
                            capture.observe(event)
                        if project.args.profile:
                            if kind in ("ready", "applied", "rerun"):
                                if kind != "rerun":
                                    sources = project.profile_sources
                                frame = _Frame(sources, event)
                            elif kind == "waiting":
                                _deliver_profile(frame, event, emit, project.args)
                                frame = None
                        if kind == "probe":
                            if project.args.probe_stream and (not bound[1] or event.get("line") != bound[1]):
                                raise ValueError("unexpected live probe position")
                            if ("caller" in event) != project.args.probe_caller:
                                raise ValueError("unexpected interpreter probe caller field")
                            if (not _valid_chain(event, project.args.caller_depth)
                                    or "_caller_inputs" in event or "_ancestor_inputs" in event):
                                raise ValueError("unexpected interpreter probe caller chain")
                            if project.args.probe_caller:
                                _resolve_callers(event, sources, project.args.caller_depth, sent_callers, plans,
                                                 return_depth=project.args.return_depth)
                            _focused(event, bound[2])
                        emit(event)
                if writes:
                    packet = packet[parent.send(packet):] or None
                request = requests.take()
                if request:
                    action = "state" if request.inspect else "ui" if request.ui else "rerun"
                    try:
                        if request.ui and not live_ui:
                            raise ValueError("this interpreter does not support live UI")
                        if request.state and not request.ui and not live_state:
                            raise ValueError("this interpreter does not support live state")
                        if not run:
                            raise ValueError("this interpreter does not support reruns")
                        at_boundary = waiting or (request.ui and not cooperative and generation > 0)
                        if (sent or not at_boundary or (builds.problem is not None and
                                not (request.inspect or request.ui)) or
                                (generation, run) != (request.generation, request.run)):
                            raise ValueError(f"{action} requires the current accepted frame")
                        if request.inspect or request.ui:
                            if project.snapshot() != project.states:
                                raise Changed
                            opcode = 0xfffffffc if request.ui else 0xfffffffe
                            data = struct.pack("!III", opcode, 0, 0) + request.state
                        else:
                            data, location, focus = project.rerun(request, builds.active, bound)
                            incoming = location, focus
                        packet, sent = memoryview(data), action
                        del data
                    except (Changed, ValueError, KeyError, OSError, subprocess.TimeoutExpired) as error:
                        message = (f"source changed before {action}" if isinstance(error, Changed)
                                   else str(error)[:4096])
                        emit(dict(event=action + "_rejected", message=message, pid=vm.pid,
                                  generation=generation, run=run or 1))
                    del request
                # A burst of small writes can wake select thousands of times.
                # Keep checking source changes at the normal idle cadence
                # without walking the dependency tree for every pipe read.
                output_only = capture and reads == [capture.stream] and not writes and not request
                if not sent and (not output_only or time.monotonic() >= next_scan):
                    update = builds.poll(generation, vm.pid)
                    if capture:
                        next_scan = time.monotonic() + 0.06
                    if update:
                        replacement, focus = update
                        packet, sent = memoryview(replacement), "edit"
                        incoming = project.location, focus
        finally:
            # EOF also covers a launcher crash. A cooperative application
            # receives 0 at its next point and can run normal cleanup.
            parent.close()
            try:
                deadline = time.monotonic() + 5
                if capture:
                    capture.finish(vm, deadline)
                status = vm.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                vm.terminate()
                try:
                    status = vm.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    vm.kill()
                    status = vm.wait()
            emit(dict(event="stopped", generation=generation, pid=vm.pid, status=status,
                      **({"run": run} if run else {})))
    return 0 if cancelled() and status == -signal.SIGTERM else status


def _session_limit(parser, args, name, maximum, default=None):
    """Consume private SDK options before any subprocess inherits them."""
    raw = os.environ.pop(f"NIL_HIVE_{name.upper()}_LIMIT", None)
    if args.events_fd is None or raw is None:
        return default
    if not (1 <= len(raw) <= len(str(maximum)) and raw.isascii() and raw.isdecimal()
            and 1 <= int(raw) <= maximum):
        parser.error(f"invalid live {name} limit")
    return int(raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    parser.add_argument("-I", dest="includes", type=Path, action="append", default=[])
    parser.add_argument("--events-fd", type=int, help="private connected SDK event socket")
    parser.add_argument("--_buffered", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--wait-for-fix", action="store_true",
                        help="keep watching on initial analysis errors")
    parser.add_argument("--production", action="store_true",
                        help="compile once per successful edit using production test pruning")
    parser.add_argument("--events", type=Path, help="create a new private JSON-lines event log")
    parser.add_argument("--source", type=Path, help="source containing the probe")
    loc = parser.add_mutually_exclusive_group()
    loc.add_argument("--probe", nargs=2, metavar=("FUNCTION", "ID"))
    loc.add_argument("--line", type=int, help="one-based Ny or Matrix source line")
    parser.add_argument("--effects", action="store_true")
    mode = os.environ.pop("NIL_HIVE_PROFILE", None)
    parser.set_defaults(profile={"1": True, "counts": "counts"}.get(mode, False))
    profiling = parser.add_mutually_exclusive_group()
    profiling.add_argument("--profile", action="store_true", help="measure VM work per completed frame")
    profiling.add_argument("--counts-only", dest="profile", action="store_const", const="counts",
                           help="measure VM counters without timing each instruction")
    parser.add_argument("--limit", type=int, default=_rerun.DEFAULT_PROBE_LIMIT)
    parser.add_argument("--debounce-ms", type=int, default=100)
    for tool in ("compiler", "interpreter", "assembler"):
        parser.add_argument("--" + tool, type=Path)
    argv = list(sys.argv[1:] if argv is None else argv)
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    production = os.environ.pop("NIL_HIVE_PRODUCTION", None)
    if args.events_fd is not None and production is not None:
        if production != "1":
            parser.error("invalid live production option")
        args.production = True
    args.stdout_limit = _session_limit(parser, args, "stdout", _rerun.MAX_STDOUT)
    args.probe_limit = _session_limit(parser, args, "probe", _rerun.MAX_PROBE_LIMIT, args.limit)
    args.probe_hits = _session_limit(parser, args, "probe_hits", _rerun.MAX_PROBE_HITS, 1)
    stream = os.environ.pop("NIL_HIVE_PROBE_STREAM", None)
    args.probe_stream = args.events_fd is not None and stream is not None
    if args.probe_stream and (stream != "1" or args.probe_hits != 1 or args.events is not None):
        parser.error("probe_stream requires a private SDK session without --events or repeated sampling")
    caller = os.environ.pop("NIL_HIVE_PROBE_CALLER", None)
    args.probe_caller = args.events_fd is not None and caller is not None
    if args.probe_caller and (caller != "1" or not args.probe_stream or not args.profile):
        parser.error("probe_caller requires probe_stream and profile")
    args.caller_depth = _session_limit(parser, args, "caller_depth", MAX_CALLER_DEPTH, 1)
    if args.caller_depth > 1 and not args.probe_caller:
        parser.error("caller_depth above one requires probe_caller")
    arithmetic = os.environ.pop("NIL_HIVE_PROBE_ARITHMETIC", None)
    args.probe_arithmetic = args.events_fd is not None and arithmetic is not None
    if args.probe_arithmetic and (arithmetic != "1" or args.caller_depth < 2):
        parser.error("probe_arithmetic requires caller_depth above one")
    returns = os.environ.pop("NIL_HIVE_PROBE_RETURNS", None)
    args.probe_returns = args.events_fd is not None and returns is not None
    if args.probe_returns and (returns != "1" or not args.probe_arithmetic):
        parser.error("probe_returns requires probe_arithmetic")
    args.return_depth = _session_limit(parser, args, "return_depth", MAX_RETURN_DEPTH, 1)
    if args.return_depth > 1 and not args.probe_returns:
        parser.error("return_depth above one requires probe_returns")
    if os.name != "posix":
        parser.error("this live host requires POSIX descriptor inheritance")
    if args.events_fd is not None and args.events_fd < 3:
        parser.error("--events-fd must be an inherited descriptor above 2")
    if args._buffered and args.events_fd is None:
        parser.error("buffered sessions require a private SDK event socket")
    if args.line is not None and args.line <= 0:
        parser.error("--line must be positive")
    if not 1 <= args.limit <= _rerun.MAX_PROBE_LIMIT or not 0 <= args.debounce_ms <= 60000:
        parser.error("expected limit 1..128 and debounce-ms 0..60000")
    if (args.effects and not args.probe) or (args.source and not (args.probe or args.line)):
        parser.error("--effects requires --probe and --source requires a probe or line")
    parent_pid = os.getppid()
    stop = False

    def request_stop(*_):
        nonlocal stop
        stop = True

    try:
        with ExitStack() as resources:
            for sig in (signal.SIGINT, signal.SIGTERM):
                resources.callback(signal.signal, sig, signal.signal(sig, request_stop))
            folder = resources.enter_context(tempfile.TemporaryDirectory(prefix="nil-live-"))
            output = None
            if args.events:
                fd = os.open(args.events, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                output = resources.enter_context(os.fdopen(fd, "w", encoding="utf-8"))
            peer = None
            if args.events_fd is not None:
                peer = resources.enter_context(socket.socket(fileno=args.events_fd))
                if (peer.family != socket.AF_UNIX or
                        peer.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM):
                    raise ValueError("expected a connected local event stream")
                peer.getpeername()
                peer.set_inheritable(False)
                peer.settimeout(5)

            def emit(event):
                if peer is not None and peer.fileno() < 0:
                    return
                line = json.dumps(event, ensure_ascii=True, separators=(",", ":"))
                if output and event["event"] not in ("state_snapshot", "ui_result", "ui_rejected", "profile_rows"):
                    # Internal fields belong only to the private SDK peer.
                    public = line
                    if "_stdout_hex" in event or "_profile_root" in event:
                        summary = {k: v for k, v in event.items() if not k.startswith("_")}
                        public = json.dumps(summary, ensure_ascii=True, separators=(",", ":"))
                    print(public, file=output, flush=True)
                if peer is None:
                    print(line, file=sys.stderr, flush=True)
                else:
                    try:
                        peer.sendall(line.encode("ascii") + b"\n")
                    except OSError:
                        # sendall may have written only a prefix. Never append
                        # a shutdown or error event to that unfinished record.
                        peer.close()
                        raise

            requests = _rerun.Reader(peer)
            buffer_fd = None
            if args._buffered:
                # Open independently in the watcher so this descriptor does
                # not share the writer's open file description or its lock.
                buffer_fd = os.open(".", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                resources.callback(os.close, buffer_fd)

            def cancelled():
                return stop or os.getppid() != parent_pid or requests.closed()

            try:
                return _watch(_Project(args, Path(folder), buffer_fd), emit, argv[split + 1:],
                              cancelled, requests)
            except (KeyError, OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                emit({"event": "error", **_problem(error)})
                return 1
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"event": "error", **_problem(error)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
