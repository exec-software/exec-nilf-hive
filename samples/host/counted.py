"""Edit one loop bound in a Ny → Hivemind → Matrix program, then undo it."""
import json

from hive import LiveBuffer, call, cell, current, fn, link, module, span, unit


@fn(public=True)
def squares():
    total = cell(0)

    @span(current()(3))
    def row(i):
        # The first n odd numbers add up to n squared.
        with span(i + 1, 0, -1) as j:
            total.v = total.v + call("series::odd", j)

    return total.v


def main():
    files = {
        "main.ny": b"""import sums
fn main() -> i32
    println(sums::squares())
    return 0
end fn
""",
        "sums.hvb": unit(module("sums"), link("series"), squares),
        "series.matrix": b"""book series
public odd receives n as override integer returns override integer begin paragraph
    give n times 2 minus 1
end paragraph
""",
    }
    with LiveBuffer("main.ny", files, stdout_limit=32) as live:
        first = live.wait()
        graph = live.source("sums.hvb")
        bound, = graph.literal_ids("squares", 3)
        edited = live.push("sums.hvb", graph.edit("squares", {bound: 4}))
        restored = live.restore(first["generation"])
        runs = (first, edited, restored)
        totals = [int(run["stdout"]) for run in runs]
        if totals != [14, 30, 14] or any(run["pid"] != first["pid"] for run in runs):
            raise RuntimeError("Expected a fourth square, then the original three in one VM")
        print(json.dumps(dict(bound=bound, totals=totals, restored=True)))


if __name__ == "__main__":
    main()
