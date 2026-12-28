# Compare matching runs across a live reload

**Status** Accepted December 28, 2026, as part of NIL-0218.

## Problem

Stillwater replays the same animation ticks on each side of a reload.
A lower average cost can hide regressions on specific ticks. Two versions
can also miss the same number of deadlines on different frames. Comparing
separately calculated percentiles loses the correspondence between runs.

## Decision

Use `vm.profile(frames=120, paired=True, budget_ms=1000/24)` or the same
options on a `FrameWindow` replaying saved receipts. Preserve the ordinary
summary and add a `paired` section. Require comparison with the preceding
generation in the same VM. Select the usual suffix of each window, up to
`frames` runs. Reject differences in count or run numbers. Never trim an
unmatched window to its intersection. Report the actual pair count.

For each recorded metric, subtract the old integer counter from the new
one for every pair. Report the mean, minimum, maximum and nearest-rank
p50, p95 and p99 of those signed differences. Count lower, equal and
higher results and identify the earliest run at each extreme. Counts-only
profiles still provide `elapsed_ns` when the VM measures frame boundaries.
With a budget, count newly missed deadlines, recoveries and frames that
met or missed the budget both times. A frame exactly at the budget meets it.

## Tradeoffs

The query uses existing bounded summaries. It requires no guest work or
additional retained history. Matching run numbers cannot prove equal
inputs or state. Replay equivalent inputs, exclude warmup explicitly
and check the reported frame count. Host load and instrumentation can
affect elapsed times. The per-run differences describe that measurement
session and cannot establish presentation speed on another device.

## Verification

Run `hive.frame-window` and `hive.live-profile` in the parent framework.
Check mixed gains, ties and regressions, budget crossings with identical
miss counts, unequal histories, a skipped generation and integer deltas
above floating-point precision. In the live test, reject an incomplete
replay after a reload and then match the full two-run window. Confirm
that querying the profile leaves the VM on the same run.
