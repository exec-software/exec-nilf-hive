"""A single-owner client for checked edits in a running NIL program.

    with LiveSession("main.ny", source="accumulator.hvb", probe=("advance", 6)) as vm:
        vm.wait()
        vm.apply(Source("accumulator.hvb").edit("advance", {3: 100}))
        print(vm.probe["values"])

The host launches once. Source saves replace code. Explicit reruns can
supply new arguments or move a probe in the already loaded program.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import time
from types import MappingProxyType

from . import _rerun
from .editor import Source, _sdk_root
from .regression import _trace_target

_RUN = """import sys,runpy
sys.path.insert(0,sys.argv.pop(1))
runpy.run_module('hive.live',run_name='__main__',alter_sys=True)
"""
_MAX_EVENT = 1024 * 1024
MAX_CALLER_DEPTH = 8
MAX_RETURN_DEPTH = 8


@dataclass(frozen=True, eq=False)
class LiveCheckpoint:
    """Selected mutable globals at one completed boundary, local to one session."""

    pid: int
    generation: int
    run: int
    _values: MappingProxyType = field(repr=False)
    _owner: object = field(repr=False)

    @property
    def names(self):
        return tuple(self._values)

    def __getitem__(self, name):
        """Look up a saved value without another request to the VM."""
        return self._values[name]


class LiveError(RuntimeError):
    """A failed build, incompatible edit, protocol error or early exit."""

    def __init__(self, event):
        self.event = event
        super().__init__(event.get("message") or
                         f"live program stopped with status {event.get('status')}")


def _decode_event(line):
    try:
        event = json.loads(line)
        if isinstance(event, dict) and isinstance(event.get("event"), str):
            return event
    except (ValueError, RecursionError):
        pass
    raise LiveError({"message": "malformed JSON event on the live SDK channel"})


def _valid_caller(value):
    """A portable site uses the same normalized names and IDs as a trace target."""
    if value is None:
        return True
    if not isinstance(value, dict) or not isinstance(value.get("file"), str):
        return False
    probe = None if "line" in value else (value.get("function"), value.get("id"))
    try:
        return _trace_target(value["file"], value.get("line"), probe) == value
    except ValueError:
        return False


def _confirmed_depth(event, depth, name="caller_depth"):
    if depth == 1:
        return name not in event
    return type(event.get(name)) is int and event[name] == depth


def _confirmed_option(event, name, enabled):
    """Optional modes are absent unless both peers opt in."""
    return event.get(name) is True if enabled else name not in event


def _valid_arithmetic(event, *, chains=False):
    from .arithmetic import valid_observation
    rows = event.get("_arithmetic")
    if not isinstance(rows, list) or len(rows) != len(event["ancestors"]):
        return False
    # Each row belongs to the site immediately inside the next verified call.
    sites = [event["caller"], *event["ancestors"]]
    return all(valid_observation(row, chains=chains) and (not row or "id" in site)
               for site, row in zip(sites, rows))


def _valid_chain(event, depth):
    """Both hops use the same contiguous, nearest-first wire shape."""
    if depth == 1:
        return "ancestors" not in event
    sites = event.get("ancestors")
    return (isinstance(sites, list) and len(sites) < depth
            and (not sites or event.get("caller") is not None) and None not in sites)


def _valid_bindings(event):
    if "_caller_inputs" not in event and "_ancestor_inputs" not in event:
        return True
    from .causes import _valid_inputs
    if "_caller_inputs" in event:
        if not (event.get("caller") and "id" in event["caller"]
                and _valid_inputs(event["_caller_inputs"], live=True)):
            return False
    if "_ancestor_inputs" in event:
        bindings = event["_ancestor_inputs"]
        slots = {str(i) for i, site in enumerate(event.get("ancestors", ())) if "id" in site}
        if (not isinstance(bindings, dict) or not bindings or not bindings.keys() <= slots
                or not all(_valid_inputs(inputs, live=True) for inputs in bindings.values())):
            return False
    return True


class LiveSession:
    """Launch directly with entry=... or through Djinn with project=....

    production=True uses the checked binary build's dependency report.
    The default also analyzes test bodies before building each edit.

    read(0) is nonblocking. wait() consumes events through the next completed
    frame. probe holds the first hit and probes holds the ordered hits
    retained for this run. Set probe_hits (1..128, default 1) to collect
    repeated visits to the first matching instruction. With probe_hits > 1,
    the waiting event reports the total probe_count. Alternatively set
    probe_stream=True and use consume_probes() to process every visit
    without retaining previews. A run above 65,536 visits fails at the
    waiting boundary. Set probe_caller=True with streaming and profiling
    to receive the direct call site on each probe, or None if unavailable.
    caller_depth=2..8 also collects outer sites in ancestors, nearest first.
    A chain ends at the first unverified location. Set probe_arithmetic=True
    at depth 2 or greater for fingerprinted intermediate graph operands.
    With arithmetic enabled, set probe_returns=True to include evidence
    from completed graph calls in those same callers. return_depth=1
    observes each direct result. Set it to 2..8 to inspect calls that
    contributed to those results. This bound is independent of caller_depth.
    state holds the migration receipt from the last accepted code revision.
    probe_limit bounds upstream nodes and edges separately (1..128, default 8)
    for every graph probe, including probes selected on later runs.
    With profile=True, profile holds the last completed VM frame. Choose
    profile="counts" to skip per-instruction clock reads. Supply origins
    keyed by profile filename to query generator lines. A rejected
    edit or state inspection leaves it intact. Set stdout_limit to 1..65536
    to receive a bounded byte prefix, total size and truncation flag on
    each waiting event. Use a context manager or explicitly call close().
    """

    def __init__(self, entry=None, *, project=None, djinn=None, sdk=None, source=None,
                 probe=None, line=None, includes=(), args=(), wait_for_fix=True, profile=False,
                 origins=None, cwd=None, stdin=None, stdout=None, stderr=None, stdout_limit=None,
                 probe_limit=_rerun.DEFAULT_PROBE_LIMIT, probe_hits=1, probe_stream=False,
                 probe_caller=False, caller_depth=1, probe_arithmetic=False, probe_returns=False,
                 return_depth=1, production=False, _buffered=False):
        if os.name != "posix":
            raise OSError("live sessions require POSIX")
        if (entry is None) == (project is None):
            raise ValueError("supply exactly one of entry or project")
        if _buffered and project is not None:
            raise ValueError("buffered sessions require a direct entry")
        if project is not None and (includes or cwd):
            raise ValueError("Djinn resolves include paths and cwd from the project")
        if djinn is not None and project is None:
            raise ValueError("djinn requires a project")
        if probe is not None and line is not None:
            raise ValueError("choose a graph probe or a source line")
        if source is not None and probe is None and line is None:
            raise ValueError("source requires a graph probe or a line")
        if type(probe_limit) is not int or not 1 <= probe_limit <= _rerun.MAX_PROBE_LIMIT:
            raise ValueError(f"probe_limit must be an integer from 1 to {_rerun.MAX_PROBE_LIMIT}")
        self._probe_limit = probe_limit
        if type(probe_hits) is not int or not 1 <= probe_hits <= _rerun.MAX_PROBE_HITS:
            raise ValueError(f"probe_hits must be an integer from 1 to {_rerun.MAX_PROBE_HITS}")
        if type(probe_stream) is not bool or (probe_stream and probe_hits != 1):
            raise ValueError("probe_stream must be a boolean and cannot be combined with repeated sampling")
        self._probe_hits = probe_hits
        self._probe_stream = probe_stream
        self._probe_consumer = None
        self._probes = []
        self._reset_probes()
        if isinstance(args, (str, bytes)) or isinstance(includes, (str, bytes)):
            raise TypeError("args and includes require sequences of arguments")
        if subprocess.PIPE in (stdin, stdout, stderr):
            raise ValueError("pass a file, inherited stream or DEVNULL, not an undrained pipe")
        if stdout_limit is not None:
            if type(stdout_limit) is not int or not 1 <= stdout_limit <= _rerun.MAX_STDOUT:
                raise ValueError(f"stdout_limit must be an integer from 1 to {_rerun.MAX_STDOUT}")
            if stdout is not None:
                raise ValueError("choose stdout or stdout_limit")
            # Only the interpreter's pipe belongs to a frame. Suppress any
            # launcher chatter, including output from an older SDK host.
            stdout = subprocess.DEVNULL
        self._stdout_limit = stdout_limit

        if type(production) is not bool:
            raise TypeError("production must be a boolean")
        self._production = production
        if type(profile) is not bool and not (type(profile) is str and profile == "counts"):
            raise TypeError("profile must be a boolean or 'counts'")
        if type(probe_caller) is not bool or (probe_caller and not (probe_stream and profile)):
            raise ValueError("probe_caller must be a boolean and requires probe_stream and profile")
        self._probe_caller = probe_caller
        if type(caller_depth) is not int or not 1 <= caller_depth <= MAX_CALLER_DEPTH:
            raise ValueError(f"caller_depth must be an integer from 1 to {MAX_CALLER_DEPTH}")
        if caller_depth > 1 and not probe_caller:
            raise ValueError("caller_depth above one requires probe_caller=True")
        self._caller_depth = caller_depth
        if type(probe_arithmetic) is not bool or (probe_arithmetic and caller_depth < 2):
            raise ValueError("probe_arithmetic must be a boolean and requires caller_depth above one")
        self._probe_arithmetic = probe_arithmetic
        if type(probe_returns) is not bool or (probe_returns and not probe_arithmetic):
            raise ValueError("probe_returns must be a boolean and requires probe_arithmetic=True")
        self._probe_returns = probe_returns
        if type(return_depth) is not int or not 1 <= return_depth <= MAX_RETURN_DEPTH:
            raise ValueError(f"return_depth must be an integer from 1 to {MAX_RETURN_DEPTH}")
        if return_depth > 1 and not probe_returns:
            raise ValueError("return_depth above one requires probe_returns=True")
        self._return_depth = return_depth
        if origins is not None and not profile:
            raise ValueError("origins require profile=True or 'counts'")
        self._profiling = profile
        self._profile_root = None
        self._profile_rows = []
        self.profile = None
        if profile:
            from .frames import FrameWindow
            self._history = FrameWindow(origins=origins)
        self.pid = self.status = self.last = self.state = None
        self._checkpoint_owner = object()
        self.generation = self.run = 0
        self._at_boundary = False
        self._pending = self._cooperative = None
        self._buffer = bytearray()
        self._closed = self._eof = self._stopping = False
        self._invalid_stream = False
        self._revision = {}
        root = Path(sdk or _sdk_root()).resolve()
        self._via_djinn = project is not None
        folder = Path(project if project is not None else cwd or ".").resolve()
        if project is not None and folder.is_file():
            folder = folder.parent
        env = dict(os.environ, NIL_SDK=str(root))
        # Djinn already transports the environment to its isolated SDK host.
        # The host consumes these settings before launching the guest.
        env.pop("NIL_HIVE_PRODUCTION", None)
        if production:
            env["NIL_HIVE_PRODUCTION"] = "1"
        env.pop("NIL_HIVE_PROFILE", None)
        env.pop("NIL_HIVE_STDOUT_LIMIT", None)
        env.pop("NIL_HIVE_PROBE_LIMIT", None)
        env.pop("NIL_HIVE_PROBE_HITS_LIMIT", None)
        env.pop("NIL_HIVE_PROBE_STREAM", None)
        env.pop("NIL_HIVE_PROBE_CALLER", None)
        env.pop("NIL_HIVE_CALLER_DEPTH_LIMIT", None)
        env.pop("NIL_HIVE_PROBE_ARITHMETIC", None)
        env.pop("NIL_HIVE_PROBE_RETURNS", None)
        env.pop("NIL_HIVE_RETURN_DEPTH_LIMIT", None)
        if probe_returns:
            env["NIL_HIVE_PROBE_RETURNS"] = "1"
            if return_depth > 1:
                env["NIL_HIVE_RETURN_DEPTH_LIMIT"] = str(return_depth)
        if probe_arithmetic:
            env["NIL_HIVE_PROBE_ARITHMETIC"] = "1"
        if probe_caller:
            env["NIL_HIVE_PROBE_CALLER"] = "1"
            if caller_depth > 1:
                env["NIL_HIVE_CALLER_DEPTH_LIMIT"] = str(caller_depth)
        if probe_stream:
            env["NIL_HIVE_PROBE_STREAM"] = "1"
        elif probe_hits > 1:
            env["NIL_HIVE_PROBE_HITS_LIMIT"] = str(probe_hits)
        if probe_limit != _rerun.DEFAULT_PROBE_LIMIT:
            env["NIL_HIVE_PROBE_LIMIT"] = str(probe_limit)
        if stdout_limit is not None:
            env["NIL_HIVE_STDOUT_LIMIT"] = str(stdout_limit)
        if profile:
            env["NIL_HIVE_PROFILE"] = "counts" if profile == "counts" else "1"
        if project is None:
            package = root if (root / "hive/live.py").is_file() else root / "hive.zip"
            # The launcher runs isolated, so a wrong root only surfaces as an
            # ImportError inside a child whose streams the caller owns. Name
            # the paths here instead, while the setting is still in view.
            if not (root / "hive/live.py").is_file() and not package.is_file():
                raise ValueError(
                    f"no Hivemind package under {root}: expected a checkout containing "
                    f"hive/live.py or an SDK containing hive.zip. Set NIL_SDK to that "
                    f"directory, or pass sdk=, rather than to its tools directory")
            command = [sys.executable, "-I", "-S", "-B", "-u", "-c", _RUN, package, entry]
            if _buffered:
                command.append("--_buffered")
            for path in includes:
                command.extend(["-I", path])
            prefix = "--"
        else:
            driver = Path(djinn).resolve() if djinn else folder / ".execute/djinn.an"
            command = [driver, "live", "--project", folder]
            prefix = "--live-"
        if wait_for_fix:
            command.append(prefix + "wait-for-fix")
        if source is not None:
            command.extend([prefix + "source", source])
        if probe is not None:
            fn, key = probe
            command.extend([prefix + "probe", fn, str(key)])
        if line is not None:
            command.extend([prefix + "line", str(line)])

        parent, child = socket.socketpair()
        try:
            with child:
                command.extend([prefix + "events-fd", str(child.fileno())])
                if project is not None:
                    command.append("--live-args")
                command.extend(["--", *args])
                self._process = subprocess.Popen(
                    command, cwd=folder, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
                    start_new_session=True, pass_fds=(child.fileno(),))
        except BaseException:
            parent.close()
            raise
        self._channel = parent

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @property
    def done(self):
        return self._closed or self._eof or self.status is not None

    @property
    def probe_hits(self):
        """Maximum number of probe events retained per run."""
        return 0 if self._probe_stream else self._probe_hits

    @property
    def probe_stream(self):
        """Whether this session streams visits without retaining them."""
        return self._probe_stream

    @property
    def probe_caller(self):
        """Whether each streamed probe includes its immediate call site."""
        return self._probe_caller

    @property
    def caller_depth(self):
        """Maximum observed sites including the immediate caller."""
        return self._caller_depth

    @property
    def probe_arithmetic(self):
        """Whether probes include arithmetic evidence from intermediate callers."""
        return self._probe_arithmetic

    @property
    def probe_returns(self):
        """Whether to trace completed calls in intermediate graph calculations."""
        return self._probe_returns

    @property
    def return_depth(self):
        """Maximum completed call levels, counting the directly consumed result."""
        return self._return_depth

    @property
    def probes(self):
        """The current run's retained hits in execution order."""
        return tuple(self._probes)

    @contextmanager
    def consume_probes(self, callback):
        """Deliver each streamed probe read inside this block to callback(event).

        The callback runs synchronously. Keep it brief and do not re-enter the
        session. Trust a sequence only after its matching waiting receipt.
        Outside this block the session still validates and discards each hit.
        """
        if not self._probe_stream:
            raise RuntimeError("enable probe_stream=True to consume probes")
        if self._probe_consumer is not None:
            raise RuntimeError("a probe consumer is already active")
        if not callable(callback):
            raise TypeError("probe consumer must be callable")
        self._probe_consumer = callback
        try:
            yield
        finally:
            self._probe_consumer = None

    def _reset_probes(self):
        self.probe = self._probe_location = None
        self._probes.clear()
        self._probe_count = 0

    @property
    def ui(self):
        from .ui import Controls
        return Controls(self)

    def profile_frames(self, **options):
        """Summarize recorded frames without executing or resuming the program."""
        if self.profile is None:
            raise RuntimeError("enable profile=True or 'counts' and wait for a completed frame")
        return self.profile(**options)

    def _record(self, event):
        kind = event["event"]
        if "caller_numbers" in event or ("_arithmetic" in event) != (kind == "probe" and self._probe_arithmetic):
            raise LiveError({"message": "unexpected or missing live arithmetic evidence"})
        if "caller_returns" in event or ("_returns" in event) != (kind == "probe" and self._probe_returns):
            raise LiveError({"message": "unexpected or missing live return evidence"})
        if self._probe_stream and kind in ("probe", "waiting"):
            if (not self.generation or self._at_boundary
                    or any(type(event.get(key)) is not int for key in ("pid", "generation", "run"))):
                raise LiveError({"message": "unexpected live probe stream event"})
        pid = event.get("pid")
        if pid is not None:
            if self.pid is not None and self.pid != pid:
                raise LiveError({"message": "VM identity changed during a session"})
            self.pid = pid
        if kind in ("ready", "applied"):
            if event["generation"] != self.generation + 1:
                raise LiveError({"message": "out-of-order live revision"})
            self.generation = event["generation"]
            if event.get("run", 1) != 1:
                raise LiveError({"message": "invalid initial run for this revision"})
            self.run = 1
            if kind == "ready":
                self._profile_root = event.pop("_profile_root", None)
                # Hosts predating probe_limit always used eight for SDK sessions.
                limit = event.get("probe_limit", _rerun.DEFAULT_PROBE_LIMIT)
                if type(limit) is not int or limit != self._probe_limit:
                    raise LiveError({"message": "live SDK host did not confirm the requested probe_limit"})
                hits = event.get("probe_hits", 1)
                if type(hits) is not int or hits != self._probe_hits:
                    raise LiveError({"message": "live SDK host did not confirm the requested probe_hits"})
                if event.get("probe_stream", False) is not self._probe_stream:
                    raise LiveError({"message": "live SDK host did not confirm the requested probe_stream"})
                if event.get("probe_caller", False) is not self._probe_caller:
                    raise LiveError({"message": "live SDK host did not confirm the requested probe_caller"})
                for name, depth in (("caller_depth", self._caller_depth), ("return_depth", self._return_depth)):
                    if not _confirmed_depth(event, depth, name):
                        raise LiveError({"message": f"live SDK host did not confirm the requested {name}"})
                for name, enabled in (("production", self._production),
                                      ("probe_arithmetic", self._probe_arithmetic),
                                      ("probe_returns", self._probe_returns)):
                    if not _confirmed_option(event, name, enabled):
                        raise LiveError({"message": f"live SDK host did not confirm the requested {name}"})
                if event.get("stdout_limit") != self._stdout_limit:
                    raise LiveError({"message": "live SDK host did not confirm the requested stdout limit"})
                self._cooperative = event.get("cooperative")
            self._at_boundary = False
            self._reset_probes()
            self._revision = dict(event.get("digests", {}))
            self.state = event.get("state")
        elif event.get("generation", self.generation) != self.generation:
            raise LiveError({"message": "stale live event"})
        if kind == "rerun":
            if self._pending != "rerun" or event["run"] != self.run + 1:
                raise LiveError({"message": "unexpected rerun acknowledgement"})
            self.run = event["run"]
            self._pending = None
            self._at_boundary = False
            self._reset_probes()
        elif event.get("run", self.run) != self.run:
            raise LiveError({"message": "stale live run"})
        if kind == "profile_rows":
            if (not self._profiling or self._at_boundary or not event["sites"] or
                    len(self._profile_rows) + len(event["sites"]) > 16384):
                raise LiveError({"message": "unexpected live profile rows"})
            self._profile_rows.extend(event["sites"])
            return event
        if kind == "waiting":
            if self._probe_stream:
                count = event.get("probe_count")
                if type(count) is int and count > _rerun.MAX_PROBE_STREAM:
                    raise LiveError({"message": f"live probe stream exceeds {_rerun.MAX_PROBE_STREAM} visits"})
                if type(count) is not int or count != self._probe_count:
                    raise LiveError({"message": "incomplete live probe stream"})
            elif self._probe_hits > 1:
                count = event.get("probe_count")
                if (type(count) is not int or not 0 <= count < 1 << 63
                        or len(self._probes) != min(count, self._probe_hits)):
                    raise LiveError({"message": "incomplete live probe sequence"})
            if self._stdout_limit is not None:
                size, data = event.get("stdout_bytes"), event.pop("_stdout_hex", None)
                if (type(size) is not int or size < 0 or not isinstance(data, str) or
                        len(data) != 2 * min(size, self._stdout_limit)):
                    raise LiveError({"message": "incomplete live stdout receipt"})
                try:
                    event["stdout"] = bytes.fromhex(data)
                except ValueError as error:
                    raise LiveError({"message": "invalid live stdout bytes"}) from error
                if 2 * len(event["stdout"]) != len(data):
                    raise LiveError({"message": "invalid live stdout length"})
                event["stdout_truncated"] = size > self._stdout_limit
            if self._profiling:
                header = event.get("profile") or {}
                timed = self._profiling != "counts"
                if (header.get("site_count") != len(self._profile_rows) or
                        header.get("timing", True) is not timed or
                        any(header.get(k) != event[k] for k in ("pid", "generation", "run"))):
                    raise LiveError({"message": "incomplete live profile"})
                self.profile = self._history.record({**header, "sites": self._profile_rows})
                self._profile_rows = []
            self._at_boundary = True
        elif kind in ("state_snapshot", "ui_result", "rerun_rejected", "state_rejected", "ui_rejected"):
            if self._pending != kind.split("_", 1)[0]:
                raise LiveError({"message": "unexpected live command response"})
            self._pending = None
            if kind == "state_snapshot":
                for slot in event["slots"].values():
                    if slot["type"] == "text":
                        slot["value"] = bytes.fromhex(slot.pop("hex"))
                    elif slot["type"] == "f64":
                        slot["value"] = float(slot["value"])
        elif kind == "probe":
            if ("caller" in event) != self._probe_caller or not _valid_caller(event.get("caller")):
                raise LiveError({"message": "invalid or missing live probe caller"})
            if (not _valid_chain(event, self._caller_depth)
                    or (self._caller_depth > 1 and not all(map(_valid_caller, event["ancestors"])))
                    or not _valid_bindings(event)):
                raise LiveError({"message": "invalid live probe caller chain or bindings"})
            if self._probe_arithmetic and not _valid_arithmetic(event, chains=self._return_depth > 1):
                raise LiveError({"message": "invalid live arithmetic evidence"})
            if self._probe_returns:
                from .returns import valid_event
                if not valid_event(event, depth=self._return_depth):
                    raise LiveError({"message": "invalid live return evidence"})
            limit = _rerun.MAX_PROBE_STREAM if self._probe_stream else self._probe_hits
            hit = event.get("hit", 1 if limit == 1 else None)
            if (self._at_boundary or type(hit) is not int or hit != self._probe_count + 1
                    or hit > limit):
                raise LiveError({"message": "unexpected live probe hit"})
            source, line, pc = event.get("source"), event.get("line"), event.get("pc")
            location = (source, line, pc)
            if self._probe_stream and (
                    not isinstance(source, str) or not source or type(line) is not int or line < 1
                    or type(pc) is not int or pc < 0
                    or not isinstance(event.get("values", event.get("locals")), dict)):
                raise LiveError({"message": "invalid live probe event"})
            if self._probe_location is not None and location != self._probe_location:
                raise LiveError({"message": "live probe location changed during a run"})
            self._probe_location = location
            self._probe_count = hit
            if self._probe_stream:
                return event  # Do not retain a streamed preview in last, probe or probes.
            if not self._probes:
                self.probe = event
            self._probes.append(event)
        if kind == "stopped":
            self.status = event["status"]
        self.last = event
        return event

    def read(self, timeout=0):
        """Consume one complete event or return None if none is ready."""
        if self.done:
            return None
        deadline = time.monotonic() + timeout
        while True:
            if self._invalid_stream:
                self._buffer.clear()
            end = self._buffer.find(b"\n")
            if end > _MAX_EVENT or (end < 0 and len(self._buffer) > _MAX_EVENT):
                self._invalid_stream = True
                self.stop()
                raise LiveError({"message": "oversized SDK event"})
            if end >= 0:
                line = self._buffer[:end]
                del self._buffer[:end + 1]
                try:
                    event = self._record(_decode_event(line))
                except LiveError:
                    # Drain pending events on close without parsing them.
                    # An older host can already have sent a probe after a
                    # missing receipt. Preserve the original protocol error.
                    self._invalid_stream = True
                    self.stop()
                    raise
                if event["event"] == "profile_rows":
                    continue
                if event["event"] == "probe" and self._probe_consumer is not None:
                    self._probe_consumer(event)
                return event
            if not select.select([self._channel], [], [], max(0, deadline - time.monotonic()))[0]:
                return None
            part = self._channel.recv(65536)
            if not part:
                self._eof = True
                if self._invalid_stream:
                    return None
                if self._buffer:
                    self._buffer.clear()
                    raise LiveError({"message": "live SDK channel closed mid-event. Drain each session promptly"})
                if self.last and self.last["event"] == "error":
                    return None
                code = self._process.poll()
                msg = "live launcher closed without a final VM event"
                if code is not None:
                    msg += f" (exit {code})"
                if self._via_djinn and self.last is None:
                    msg += ". Run djinn audit in the project directory and check the Djinn live log"
                return self._record({"event": "error", "message": msg})
            self._buffer.extend(part)

    def wait(self, kind="waiting", *, timeout=120, after=None):
        """Wait for a fresh event. Fail fast on a rejection or terminal error."""
        deadline = time.monotonic() + timeout
        while not self.done:
            event = self.read(max(0, deadline - time.monotonic()))
            if event is None:
                break
            if event["event"] == kind and (after is None or self.generation > after):
                return event
            if (kind in ("rerun", "state_snapshot", "ui_result") and self._pending
                    and event["event"] == "rejected"):
                # An overlapping save can fail before the watcher sees the
                # request. Drain its receipt so the next request is unambiguous.
                continue
            if event["event"] in ("error", "rejected", "rerun_rejected", "state_rejected",
                                  "ui_rejected", "stopped"):
                raise LiveError(event)
        if self.done:
            raise LiveError(self.last or {"message": "session closed"})
        raise TimeoutError(f"no {kind} event within {timeout}s")

    def _require_boundary(self, *, ui=False):
        active_ui = ui and self._cooperative is False and self.generation > 0
        if self.done or self._stopping or self._pending or not (self._at_boundary or active_ui):
            raise RuntimeError("wait for the running program at a frame boundary first")

    def _ui_request(self, data: bytes, timeout=120):
        self._require_boundary(ui=True)
        self._channel.sendall(_rerun.ui(self.generation, self.run, data))
        self._pending = "ui"
        return self.wait("ui_result", timeout=timeout)

    def request_inspect_state(self, *names):
        """Request exact storage names at the waiting frame without resuming it."""
        self._require_boundary()
        self._channel.sendall(_rerun.inspect(self.generation, self.run, names))
        self._pending = "state"

    def inspect_state(self, *names, timeout=120):
        """Return selected slots with type, mutability and value. Text is bytes."""
        self.request_inspect_state(*names)
        return self.wait("state_snapshot", timeout=timeout)["slots"]

    def checkpoint(self, *names, timeout=120):
        """Remember inputs for the next run without advancing the program."""
        slots = self.inspect_state(*names, timeout=timeout)
        updates = {}
        for name in names:
            if not slots[name]["mutable"]:
                raise ValueError(f"cannot checkpoint immutable global {name!r}")
            updates[name] = slots[name]["value"]
        # A read budgets text alone. A replay must also fit names and framing.
        _rerun.encode_updates(updates)
        return LiveCheckpoint(self.pid, self.generation, self.run,
                              MappingProxyType(updates), self._checkpoint_owner)

    def replay(self, checkpoint, *, args=None, source=None, probe=_rerun.KEEP, line=None,
               timeout=120):
        """Apply captured globals together and execute one run of the current code.

        Other globals, suspended locals, arguments and probe remain live.
        Pass args or a probe change as for rerun(). Effects are not undone.
        """
        if not isinstance(checkpoint, LiveCheckpoint):
            raise TypeError("replay requires a LiveCheckpoint")
        if checkpoint._owner is not self._checkpoint_owner:
            raise ValueError("checkpoint belongs to another live session")
        # Accepted migrations preserve each existing slot's name, type and
        # mutability. The ordinary rerun checks the current boundary atomically.
        return self.rerun(updates=checkpoint._values, args=args, source=source,
                          probe=probe, line=line, timeout=timeout)

    def request_rerun(self, *, args=None, source=None, probe=_rerun.KEEP, line=None, updates=None):
        """Schedule one run at the last observed boundary without rebuilding.

        By default keep arguments and probe. Use args=[] to clear arguments
        or probe=None to detach the probe. A new location can be a graph
        (function, node) or a text line in a checked dependency. Pass updates
        as a mapping from exact storage names to scalar values. Consume
        rerun, optional probe and waiting events with read() or wait().
        """
        self._require_boundary()
        packet = _rerun.encode(self.generation, self.run, args, source, probe, line, updates)
        self._channel.sendall(packet)
        self._pending = "rerun"

    def rerun(self, *, args=None, source=None, probe=_rerun.KEEP, line=None, updates=None, timeout=120):
        """Request another run and wait for its exact completed frame."""
        generation, run = self.generation, self.run + 1
        deadline = time.monotonic() + timeout
        self.request_rerun(args=args, source=source, probe=probe, line=line, updates=updates)
        ack = self.wait("rerun", timeout=max(0, deadline - time.monotonic()))
        result = self.wait(timeout=max(0, deadline - time.monotonic()))
        if (generation, run) != (self.generation, self.run):
            raise LiveError({"message": "a code change superseded this rerun", "frame": result})
        if "updated" in ack:
            result["updated"] = ack["updated"]
        return result

    def apply(self, candidate: Source, *, timeout=120):
        """Save a checked graph and wait for the frame containing these exact bytes.

        A VM-level rejection leaves the proposed source on disk for repair.
        The previous generation keeps running. External writers are never
        overwritten to try to roll back a failed revision.
        """
        self._require_boundary()
        data = bytes(candidate)
        if candidate.path.read_bytes() == data:
            raise ValueError("edit has no changes")
        generation = self.generation
        path = candidate.save()
        result = self.wait(after=generation, timeout=timeout)
        if self._revision.get(str(path)) != hashlib.sha256(data).hexdigest():
            raise LiveError({"message": "observed a different source revision", "frame": result})
        return result

    def stop(self):
        """Request cooperative shutdown. The event side remains open for the final status."""
        if not self._stopping and not self._closed:
            self._stopping = True
            try:
                self._channel.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def close(self):
        if self._closed:
            return
        self.stop()
        deadline = time.monotonic() + 9
        try:
            while not self.done and time.monotonic() < deadline:
                self.read(max(0, deadline - time.monotonic()))
        finally:
            self._channel.close()
            self._closed = True
            # Reap only our own foreground group. Its leader can exit before
            # the worker finishes, so drain the dedicated event channel first.
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    self._process.wait(timeout=2)
                    break
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(self._process.pid, sig)
                    except ProcessLookupError:
                        pass
            self._process.wait(timeout=2)
