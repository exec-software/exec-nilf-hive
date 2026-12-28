# Compare bounded windows of completed VM runs

**Status** Accepted December 28, 2026, as part of NIL-0212.

## Problem

One still frame hid periodic animation costs. Comparing two raw profiles
mixed scene initialization with steady motion and gave no indication of
which ticks exceeded the budget. Existing clients already save and rank
the mapping in `vm.profile`.

## Decision

Keep that mapping and make each completed receipt callable. Collapse
validated sites into file and function counters upon receipt. A query
reads that instant's window without waking the guest. Keep at most 120
runs, 65,536 group entries and 4 MiB of names per generation for the
current and preceding generation. Report the actual range. A gap between
generations clears the comparison. Reject incomplete windows and never
fill missing counters with zero.

Use nearest-rank percentiles, per-run means and signed differences of
means across edits. Compare by source and function so graph regeneration
may renumber nodes. Rank missed runs separately. Accept the four optional
boundary measurements from NIL-0213 and NIL-0214 together. Preserve the
existing anonymous summary allowlist and full JSON format.

## Tradeoffs

Grouping loses node detail for older runs. Save the original report for
node comparisons. Holding a receipt keeps its snapshot alive. Profiling
adds host aggregation work and one VM heap scan per frame. A heap reading
can include garbage awaiting collection. Wall times include instrumentation
and probes. Counts-only mode avoids instruction clocks. Hotspots on a late
tick identify contributors and cannot establish a cause.

## Verification

Run `hive.frame-window`, `hive.live-profile` and `hive.live-wire` through
the parent project. Compare equal warm tick ranges in Stillwater before
and after an in-memory fleck edit. Confirm one VM, two generations, a
stable heap and no writes to the project.
