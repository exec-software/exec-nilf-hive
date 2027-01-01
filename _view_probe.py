"""Run one checked selection probe against two immutable sets of HVD1 leaves."""

from hashlib import sha256

from . import Graph, LiveBuffer, link
from .archive import _SEGMENT
from .data import _WIRE


def _fragments(selection):
    index, within = divmod(selection.offset, _SEGMENT)
    size = selection.codec.width
    take = min(_SEGMENT - within, size)
    spans = [(index, within, take)]
    if take < size:
        spans.append((index + 1, 0, size - take))
    return spans


def _read(g, fragments, start):
    chunks, checks = [], []
    for i, (_, within, count) in enumerate(fragments):
        path = g.call("nil::std::system::arg", start + i * 2)
        pin = g.call("nil::std::system::arg", start + i * 2 + 1)
        read = g.call("nil::std::io::read_regular_bytes", path, g(_WIRE).cast("i64"))
        part = g.choose(read.method("is_ok"),
                        lambda: g.call("nil::std::hive::hive_data_bytes",
                                       read.method("unwrap"), pin, within, count),
                        lambda: g.array(kind="u8"))
        chunks.append(part)
        checks.append(part.method("len") == count)

    # Do not print even the valid part of a selection when another leaf was refused.
    def encode():
        parts = [g.call("nil::std::core::Convert::bytes_to_hex", part) for part in chunks]
        return parts[0] if len(parts) == 1 else g.format(*parts)

    valid = checks[0] if len(checks) == 1 else g.all_of_values(*checks)
    return g.choose(valid, encode, lambda: "rejected")


def _program(first, second):
    g = Graph()
    if first == second:
        value = _read(g, first, 0)
    else:
        # A different coordinate mapping needs approval even when the new bytes
        # fit entirely inside an unchanged prefix of the old selection.
        actual = g.call("nil::std::system::arg", 0)
        approved = g.call("nil::std::system::arg", 1)

        def resolve():
            return g.choose(actual == "a", lambda: _read(g, first, 2), lambda: _read(g, second, 2))

        value = g.choose(actual == approved, resolve, lambda: "rejected")
    g.print(value)
    g.ret(0)
    program = (link("nil.std.core") + link("nil.std.system.std_sys") + link("nil.std.io.file")
               + link("nil.std.hive.data") + bytes(g))
    return program, value.id


def replay(first, second):
    selections = {"a": first, "b": second}
    spans = {key: _fragments(item) for key, item in selections.items()}
    program, node = _program(spans["a"], spans["b"])
    files = {"probe.hvb": program}
    for label, selection in selections.items():
        for i, _, _ in spans[label]:
            files[f"{label}{i}.hvd"] = bytes(selection.view._segment(i))

    def arguments(label, approved):
        args = [] if spans["a"] == spans["b"] else [label, approved]
        pins = {i: selections[approved].view._segment(i).sha256 for i, _, _ in spans[approved]}
        for i, _, _ in spans[label]:
            args.extend((f"{label}{i}.hvd", pins.get(i, "unapproved")))
        return args

    runs = []
    limit = max(32, max(first.codec.width, second.codec.width) * 2 + 1)
    with LiveBuffer("probe.hvb", files, integer_limits={}, stdout_limit=limit,
                    args=arguments("a", "a")) as live:
        for label, approved in (("a", "a"), ("b", "a"), ("b", "b"), ("a", "a")):
            event = live.vm.rerun(args=arguments(label, approved)) if runs else live.wait()
            accepted = label == approved
            data, pins = selections[label], selections[approved]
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
