"""Find a changed Ny argument behind a Hivemind wrapper in one live VM."""
import argparse
import json
from pathlib import Path

from hive import LiveBuffer, call, capture_visits, compare_visits, fn, link, module, unit


@fn(public=True)
def step(total: "i64", delta: "i64") -> "i64":
    return call("accumulator::advance", total, delta)


@fn(name="step", public=True)
def added(total: "i64", bias: "i64", delta: "i64") -> "i64":
    return call("accumulator::advance", total + bias, delta)


@fn
def combine(total: "i64", bias: "i64") -> "i64":
    return total + bias


@fn
def sum_pair(bias: "i64", total: "i64") -> "i64":
    return total + bias


@fn(name="combine")
def relay_sum(total: "i64", bias: "i64") -> "i64":
    return call("sum_pair", bias, total)


@fn(name="step", public=True)
def completed(total: "i64", bias: "i64", delta: "i64") -> "i64":
    # Both results are live. The older one carries the changed input.
    value = call("combine", total, bias)
    amount = call("combine", delta, delta - delta)
    return call("accumulator::advance", value, amount)


def main(arithmetic=False, returns=False, chain=False):
    returns = returns or chain
    arithmetic = arithmetic or returns
    here = Path(__file__).resolve().parent
    host = (here / "loop.ny").read_bytes().replace(b"import accumulator", b"import relay")
    host = host.replace(b"accumulator::advance", b"relay::step")
    if arithmetic:
        # Move the addition into the helper so the observed value alone
        # cannot distinguish a new total from a new bias.
        host = host.replace(b"total + bias, 1", b"total, bias, 1")
    helpers = (added if arithmetic else step,)
    if returns:
        helpers = (sum_pair, relay_sum, completed) if chain else (combine, completed)
    files = {"loop.ny": host, "relay.hvb": unit(module("relay"), link("accumulator"), *helpers),
             "accumulator.hvb": (here / "accumulator.hvb").read_bytes()}
    with LiveBuffer("loop.ny", files, profile="counts", probe_stream=True, stdout_limit=32,
                    probe_caller=True, caller_depth=2, probe_arithmetic=arithmetic,
                    probe_returns=returns, return_depth=2 if chain else 1) as live:
        first = live.wait()
        vm = live.vm
        mark = vm.checkpoint("total")
        ref = capture_visits(vm, mark, source="accumulator.hvb", probe=("advance", 6), frames=3)
        live.push("loop.ny", host.replace(b"then 7", b"then 9"))
        result = compare_visits(vm, ref, mark)
        change, = result["differences"]
        why = change["explanation"]
        origin, = why["origins"]
        if chain:
            outer = origin["returned"]
            call_origin, = outer["operands"]
            inner = call_origin["returned"]
            origin, = inner["operands"]
            resumed, host_line = origin["upstream"]
            if (outer["site"] != dict(file="relay.hvb", function="combine", id=4)
                    or call_origin["path"] != [3] or call_origin["op"] != "call"
                    or inner["site"] != dict(file="relay.hvb", function="sum_pair", id=4)
                    or origin["path"] != [1, 3] or origin["argument"]["slot"] != 0
                    or origin["argument"]["after"] != 2
                    or resumed["caller"] != dict(file="relay.hvb", function="step", id=4)
                    or resumed["argument"]["slot"] != 1 or resumed["argument"]["after"] != 2):
                raise RuntimeError("Expected the first combine to pass bias in slot zero of sum_pair")
        elif returns:
            returned = origin["returned"]
            origin, = returned["operands"]
            if (returned["site"] != dict(file="relay.hvb", function="combine", id=4)
                    or origin["path"] != [2, 3] or origin["argument"]["after"] != 2):
                raise RuntimeError("Expected the bias from the first completed call")
        elif arithmetic:
            origin, = origin["operands"]
            if origin["path"] != [2, 4] or origin["kind"] != "value_changed":
                raise RuntimeError("Expected only bias to change in the addition")
        if not chain:
            host_line, = origin["upstream"]
        if ((change["frame"], change["hit"], change["field"]) != (2, 3, "values")
                or why["status"] != "traced" or why["caller"]["function"] != "step"
                or host_line != dict(caller=dict(file="loop.ny", line=9))):
            raise RuntimeError("Expected one change through step on the third call of frame two")
        live.restore(first["generation"])
        if not compare_visits(vm, ref, mark)["matched"] or vm.pid != first["pid"]:
            raise RuntimeError("Restoring the original Ny caller must match in the same VM")
        print(json.dumps(dict(change=change, visits=result["visits"], restored=True)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arithmetic", action="store_true", help="trace the bias through the addition in step")
    parser.add_argument("--returns", action="store_true", help="trace the bias through a completed combine call")
    parser.add_argument("--chain", action="store_true", help="follow combine into sum_pair after both return")
    main(**vars(parser.parse_args()))
