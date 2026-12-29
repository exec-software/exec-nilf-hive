"""Change the inputs without changing the result, then restore the caller in one VM."""
import json
from pathlib import Path

from hive import LiveBuffer, ProbeMismatch, capture_probes, compare_probes


def main():
    files = {name: Path(__file__).with_name(name).read_bytes()
             for name in ("main.ny", "accumulator.hvb")}
    original = files["main.ny"]
    # 6 + 3 * 2 and (6 - 2) + 4 * 2 both print 12.
    edited = original.replace(b"total, 3", b"total - 2, 4")
    with LiveBuffer("main.ny", files, profile="counts", stdout_limit=32) as live:
        live.wait()
        mark = live.vm.checkpoint("total")
        before = capture_probes(live.vm, mark)
        live.push("main.ny", edited)
        after = capture_probes(live.vm, mark)
        if before["stdout"] != after["stdout"] or before["graph_digests"] != after["graph_digests"]:
            raise RuntimeError("Expected the same output and graph")
        try:
            compare_probes(after, before)
        except ProbeMismatch as difference:
            if difference.field != "matching_probes":
                raise
            print(json.dumps({"same_output": True, "changed_inputs_at": difference.site}))
        else:
            raise RuntimeError("Expected the debugger to observe different inputs")
        live.push("main.ny", original)
        restored = capture_probes(live.vm, mark)
        compare_probes(restored, before)
        print(json.dumps({"generation": restored["generation"], "matched": True}))


if __name__ == "__main__":
    main()
