# Group the measured cost of a generator line by operation

**Status** Accepted December 28, 2026, as part of NIL-0227.

## Problem

Stillwater's checked span writer expands one line into many comparisons,
selections and stores. The three most expensive IDs can account for
only a small fraction of the line. A repeated operation may dominate
in aggregate even when none of its IDs appears in that ranking.

## Decision

Call `NodeCosts.operations(row, limit=3)` with the same origin hotspot
used by `at(row)`. Validate its location, total and mean against the
recorded batch. Group all positive contributions by operation and,
for binary and unary operations, by the recorded operator. Keep an
absent operator, a numeric code and a textual spelling distinct.

Return each group's distinct contributing node count, total and mean
over all recorded frames. Rank by descending total, then by operation
name. Within a tied operation order absent operators first, then
numeric codes in ascending order and spellings in lexical order.
Apply the limit after grouping. The returned totals plus `remainder`
equal the cost of the line. Keep `at(row)` unchanged for ID lookups.

## Tradeoffs

Each query scans the bounded node totals and builds a temporary table
for one line. The collector retains no additional history. A group
can combine nodes from different branches. Its node count measures
distinct IDs contributing to the chosen metric over the batch. Use
the individual ID ranking to investigate a specific instruction.

## Verification

Run the parent framework's `hive.frame-window` test. Compare an operation
spanning several IDs with a one-ID ranking and reconcile truncated and
complete results. Check repeated executions, frames with no contribution,
mixed operator representations, ties, invalid limits and stale hotspots.
Use Stillwater's `--by-origin` profile to compare grouped totals with the
same generator line across a live edit.
