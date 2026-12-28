# Rank measured graph calls across live frames

**Status** Accepted December 28, 2026, as part of NIL-0215.

## Problem

An edit can change which helper runs while leaving the caller's overall
dispatch count unchanged. A regenerated graph can split one call over
several nodes or assign it a new ID. A single-frame comparison cannot
show whether the change persists over several ticks.

## Decision

Add `vm.profile(group="target")` to the existing passive frame window.
Sum measured calls by source file, caller function and target spelling.
Keep only positive counts for named graph targets. Charge each distinct
key and its UTF-8 name bytes against the existing per-generation limits.
The window keeps no additional node records and never resumes the VM.

Use `calls` as the sole ranking metric for this group. Reject other sorts
and captures missing call counters. Keep every dispatch without a known
graph target in `unattributed`, including implicit calls and VM work.
Apply the same accounting to missed-budget frames. Compare per-frame
means across adjacent generations, counting an absent target as zero
when both generations measured calls.

## Tradeoffs

The target is the spelling present at the call site. Dynamic dispatch
can reach several implementations under that spelling. Instruction
time and allocations at a call site cannot measure the full cost of
its callee. The extra target keys can shorten history for wide graphs.
The reported frame range reflects any eviction.

## Verification

Run `hive.frame-window` and `hive.live-profile` in the parent framework.
Check distinct callers with the same target, renumbered nodes, missed
budgets, memory limits and legacy captures. In a live VM, edit the
guard on the `accept` call. Its mean must fall from three to zero while
the independent print calls remain unattributed.
