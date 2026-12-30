"""Emit a Hivemind program that builds a second graph in the NIL runtime."""

from pathlib import Path
from hive import annotation, call, fn, link, module, show, unit


@fn(annotations=[annotation("signature", "layout")])
def cost(x):
    return x * 2 + 2


@fn
def main():
    graph = call("hive_graph", "relay", "cost", call("layout_names"))
    x = call("hive_param", graph, 0)
    k = call("hive_int", graph, 2)
    result = x * k + k
    show(call("layout"))
    show(cost(5))
    return call("snapshots::save", result, k)


if __name__ == "__main__":
    Path("author.hvb").write_bytes(unit(module("author"), link("nil.std.hive"),
                                        link("snapshots"), cost, main))
