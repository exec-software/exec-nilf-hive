# Choose a lazy branch from a graph value

**Status** Accepted December 28, 2026, as part of NIL-0215.

## Problem

Stillwater often computes one of two results per pixel. Writing
`test.select(a(), b())` puts both computations on the execution path.
The unused computation can spend time, change state or raise a fault.
The lazy form was available as a free function but missing beside
`Value.select`. Passing functions to `select` led to an error about
encoding a constant.

## Decision

Add `test.choose(lambda: a(), lambda: b())` as a direct call to
`Graph.choose`. Python traces both builders once into separate regions.
NIL executes only the selected region. Build the guarded work inside
the callbacks. Capturing an already computed value leaves its work
outside the choice.

Keep `select` eager. Its two values can depend on ordered effects.
Check both arms at the graph entry point before emitting literals or
tracing callbacks. On a mix-up, identify the first invalid arm and name
the alternative. Methods and free functions share these checks and the
existing graph v1 encodings for `g_choose` and `g_select`.

## Tradeoffs

Regions add control flow and a yield per arm. A select remains useful
for cheap inputs that are already available. Keeping the choice explicit
preserves the order of writes and faults in existing programs. Python
side effects in builders still happen during authoring.

## Verification

Run `hive.choices`, `hive.choose` and `hive.short-circuit` in the parent
project. Compare the bytes from methods and free functions and round-trip
them through the assembler. In text NIL, binary NIL and native builds,
verify that each lazy choice makes one write and each eager selection
makes both in order. A fault in the false arm must reach the handler
only when selected for `choose` and on both paths for `select`. Check
argument diagnostics and graph IDs after a rejected call.
