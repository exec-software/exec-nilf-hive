"""Run one checked scalar probe against two immutable sets of HVD1 leaves."""

from hashlib import sha256

from . import Graph, LiveBuffer, link
from .archive import _SEGMENT
from .data import _WIRE


def _program(fragments):
    g = Graph()
    chunks, checks = [], []
    for i, (_, within, count) in enumerate(fragments):
        path = g.call("nil::std::system::arg", i * 2)
        pin = g.call("nil::std::system::arg", i * 2 + 1)
        read = g.call("nil::std::io::read_regular_bytes", path, g(_WIRE).cast("i64"))
        part = g.choose(read.method("is_ok"),
                        lambda: g.call("nil::std::hive::hive_data_bytes",
                                       read.method("unwrap"), pin, within, count),
                        lambda: g.array(kind="u8"))
        chunks.append(part)
        checks.append(part.method("len") == count)

    # Do not print even the valid part of a word when another leaf was refused.
    def encode():
        parts = [g.call("nil::std::core::Convert::bytes_to_hex", part) for part in chunks]
        return parts[0] if len(parts) == 1 else g.format(*parts)

    valid = checks[0] if len(checks) == 1 else g.all_of_values(*checks)
    value = g.choose(valid, encode, lambda: "rejected")
    g.print(value)
    g.ret(0)
    program = (link("nil.std.core") + link("nil.std.system.std_sys") + link("nil.std.io.file")
               + link("nil.std.hive.data") + bytes(g))
    return program, value.id


def replay(first, second):
    index, within = divmod(first.offset, _SEGMENT)
    size = first.codec.width
    take = min(_SEGMENT - within, size)
    fragments = [(index, within, take)]
    if take < size:
        fragments.append((index + 1, 0, size - take))
    program, node = _program(fragments)
    files = {"probe.hvb": program}
    for label, selection in (("a", first), ("b", second)):
        for i, _, _ in fragments:
            files[f"{label}{i}.hvd"] = bytes(selection.view._segment(i))

    def arguments(label, pins):
        return [v for i, _, _ in fragments
                for v in (f"{label}{i}.hvd", pins.view._segment(i).sha256)]

    runs = []
    with LiveBuffer("probe.hvb", files, integer_limits={}, stdout_limit=32,
                    args=arguments("a", first)) as live:
        for label, data, pins in (("a", first, first), ("b", second, first),
                                  ("b", second, second), ("a", first, first)):
            event = live.vm.rerun(args=arguments(label, pins)) if runs else live.wait()
            accepted = data is pins
            expected = data.raw.hex() if accepted else "rejected"
            if (event["stdout"] != (expected + "\n").encode() or event.get("exitCode") != 0
                    or (event["pid"], event["generation"], event["run"]) != (live.vm.pid, 1, len(runs) + 1)):
                raise RuntimeError("view probe output or live session identity mismatch")
            runs.append(dict(pid=event["pid"], generation=event["generation"], run=event["run"],
                             root_sha256=data.view.archive.root_sha256,
                             expected_root=pins.view.archive.root_sha256, accepted=accepted,
                             value=data.value if accepted else None))
    return dict(schema="hive.view-replay.v1", before=first.describe(), after=second.describe(),
                probe=dict(node=node, sha256=sha256(program).hexdigest()), runs=runs)
