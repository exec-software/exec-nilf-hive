# Track added and saved work before averaging matched runs

**Status** Accepted December 28, 2026, as part of NIL-0228.

## Problem

Two drawing functions can exchange six instructions on alternating
ticks. Neither their means nor any whole-frame total changes. A replay
then reports no changed groups even though the work on each tick moved.
Likewise, a saving on one generator line can hide new work elsewhere.

## Decision

Extend `paired=True` queries with `paired.groups`. For each matched
run, combine all sites for a group before subtracting the previous
generation from the current one. Use the requested additive metric and
the same identities as the ordinary ranking. A missing key contributes
zero. Count positive differences in `added` and negative differences as
positive magnitudes in `saved` before combining runs.

Each side ranks groups by cumulative magnitude, breaking ties by group
identity. Show the number of affected runs, the largest single change
and the earliest run at that maximum. Apply the existing limit per side,
returning an omitted total and the full group count. Keep changes to
unattributed work separate. Subtract all savings from all additions,
including the unattributed amounts, to recover the signed frame change
summed over the window. Keep all sums in integer space.

## Tradeoffs

Queries revisit the bounded, collapsed samples and use temporary totals
for one pair and two directional rankings. No extra receipts, counters or
guest instrumentation are retained. The original net `changes` ranking
remains useful. Renames and relocated lines can look like new work and
removed work. Compare at helper or file scope when investigating moves.
Frame pairing still requires equivalent inputs and state.

## Verification

Run `hive.frame-window` and `hive.live-profile` in the parent framework.
Check exchanges that cancel in the means, tied peaks, file and helper
aggregation, a missing call target, counters above floating-point
precision, both truncated rankings and reconciliation of unattributed
cost. Replay Stillwater with matching origin maps and compare the line
and helper views of the same 120 runs.
