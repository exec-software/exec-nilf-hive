"""Emit a Hivemind program that builds a second graph in the NIL runtime."""

from pathlib import Path
from hive import annotation, call, fn, link, module, show, unit


@fn(annotations=[annotation("kernel", "build_adjust")])
def adjust(x, k):
    return x * k + k


@fn(annotations=[annotation("signature", "layout"), annotation("kernel", "build_cost")])
def cost(x):
    return adjust(x, 2)


@fn
def main():
    result = call("build_cost", "relay")
    k = call("hive_find_literal", result, 2)
    show(call("layout"))
    show(cost(5))
    return call("snapshots::save", result, k)


if __name__ == "__main__":
    Path("author.hvb").write_bytes(unit(module("author"), link("nil.std.hive"),
                                        link("snapshots"), adjust, cost, main))
