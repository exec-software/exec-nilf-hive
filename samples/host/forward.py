"""Find a changed Ny argument behind a Hivemind wrapper in one live VM."""
import json
from pathlib import Path

from hive import LiveBuffer, call, capture_visits, compare_visits, fn, link, module, unit


@fn(public=True)
def step(total: "i64", delta: "i64") -> "i64":
    return call("accumulator::advance", total, delta)


def main():
    here = Path(__file__).resolve().parent
    host = (here / "loop.ny").read_bytes().replace(b"import accumulator", b"import relay")
    host = host.replace(b"accumulator::advance", b"relay::step")
    files = {"loop.ny": host, "relay.hvb": unit(module("relay"), link("accumulator"), step),
             "accumulator.hvb": (here / "accumulator.hvb").read_bytes()}
    with LiveBuffer("loop.ny", files, profile="counts", probe_stream=True, stdout_limit=32,
                    probe_caller=True, caller_depth=2) as live:
        first = live.wait()
        vm = live.vm
        mark = vm.checkpoint("total")
        ref = capture_visits(vm, mark, source="accumulator.hvb", probe=("advance", 6), frames=3)
        live.push("loop.ny", host.replace(b"then 7", b"then 9"))
        result = compare_visits(vm, ref, mark)
        change, = result["differences"]
        why = change["explanation"]
        origin, = why["origins"]
        if ((change["frame"], change["hit"], change["field"]) != (2, 3, "values")
                or why["status"] != "traced" or why["caller"]["function"] != "step"
                or origin["upstream"] != [dict(caller=dict(file="loop.ny", line=9))]):
            raise RuntimeError("Expected one change through step on the third call of frame two")
        live.restore(first["generation"])
        if not compare_visits(vm, ref, mark)["matched"] or vm.pid != first["pid"]:
            raise RuntimeError("Restoring the original Ny caller must match in the same VM")
        print(json.dumps(dict(change=change, visits=result["visits"], restored=True)))


if __name__ == "__main__":
    main()
