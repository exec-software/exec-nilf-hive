# Rank the graph operations measured at a generator line

**Status** Accepted December 28, 2026, as part of NIL-0217.

## Problem

One line in Stillwater's span writer expands into checks, branches and
stores. Looking up the first few IDs at that line can suggest operations
that the VM rarely executed or skipped entirely. The line total alone
cannot tell an agent which operations accounted for the work.

## Decision

Offer a separate `NodeCosts(origins=maps, sort="instructions")` collector.
Feed `record(vm.profile)` the full receipt after each measured run.
Select one additive metric using the same names and defaults as
`FrameWindow`. Check complete captures and reconcile their counters before
adding any costs. Accept consecutive runs in one VM generation and pin
each mapped file to the first graph digest observed. A rejected receipt
leaves prior sums intact. Start a fresh collector after a reload.

Call `at(row, limit=3)` with a `group="origin"` hotspot from the same
runs and metric. Match the file, graph function, generator path, helper
and line. Verify the total and mean against the collected costs.
Rank positive contributions by descending cost, then ascending node ID.
Include the operation and any recorded unary or binary operator. Divide
each sum by the full frame count, including runs where the node did no
work. The returned totals and `remainder` reconcile even when the list
is truncated. Unmapped work stays in the frame window's `unattributed`
counter.

## Tradeoffs

The opt-in pass adds host work for validation and attribution. It keeps
one sum per contributing node and retains no raw receipts, literal
values or program output. Cap a batch at 120 runs, 16,384 distinct
nodes and 4 MiB of UTF-8 node names. Refuse an oversized batch without
silently dropping earlier contributions. A batch cannot answer queries
for arbitrary subsets of those runs. Keep the matching line report
with its collector because a line and its cost alone cannot identify
a unique execution.

## Verification

Run the framework's `hive.frame-window` tests. Confirm that a later ID
can outrank the first, ties are stable, a zero-call site is absent from
call rankings and omitted costs reconcile. Verify that stale maps,
changed operations, incomplete counters, skipped runs and a reload
cannot contaminate an existing batch. In Stillwater, profile warm ticks
with `--by-origin` and resolve measured IDs against the saved map.
