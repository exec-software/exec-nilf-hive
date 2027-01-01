# Keep fixed-layout data graphs open between edits

**Status** Accepted January 1, 2027.

## Problem

An incremental render can change one cue and one sound interval while
the host still reopens the input, constructs the baseline and publishes
a complete capture on every preview. A debugger also needs to tell a
recorded change from a manual experiment and reject stale edits.

## Decision

A single owner keeps a `DataSession` inside the lifetime of its open
capture and any borrowed views. Reserve a scratch name per source and
a destination per target. Use the same fixed layout, host transforms
and dependency limits as [one-shot recomputation](0053-incremental.md).
A session never loads transforms from a capture. The input and existing
targets must already agree with the host's transforms.

Index source intervals by start and running maximum end. Check actual
bytes for intersecting dependencies, including overlapping readers.
Schedule each affected output once in topological order. Compare the
new intermediate bytes before propagating a change. Overlay modified
leaves in memory, sharing unchanged leaves with the original archive.
Flatten successive overlays so a current view cannot retain an entire
chain of edits. A view-owned text index borrows its owner weakly and
caches a reader independent of the index. Discarding a revision can
release its decoded blocks without waiting for cyclic collection.

`bind` adopts the evidence of a recorded asset, even for identical
bytes. A byte-changing `patch` moves the entire edited source slot to
its scratch name without writer evidence. A subsequent patch that
restores the original bytes still has no observed writer. Explicitly
bind a recorded source or undo to recover its evidence. A byte-identical
patch leaves the current binding intact.

Require the current integer revision for each mutation and freeze.
Stage a complete update before installing it. Accepted edits, including
no-ops, advance the revision and clear redo. Undo and redo restore
snapshots, advance the revision and run no transforms. Selections
belong to one revision. Only explicit freeze writes a new independent
HVP1 capture, using the existing exclusive publisher. Freeze leaves
the current revision and history intact. Closing discards private state.

## Limits and tradeoffs

Allow 64 MiB summed logical source and target sizes. Retain eight prior
states by default, configurable from zero through 32, reduced so that
current and retained logical slot sizes together fit 128 MiB. This
accounts for slot payloads only. Indexes, original assets, transient
copies, callback allocations and caller-held views add memory. The
history is local and volatile. Serialize requests in the host. Callbacks
must be deterministic and free of side effects, which cannot be rolled
back. An overlay checks touched leaves on demand. Verify all inputs
when full validation is required. Freeze still reads the full capture.

A new layout or a changed transform requires a fresh baseline. A manual
edit conservatively loses attribution even for untouched parts of its
source slot. This avoids fabricating a VM visit while retaining every
original asset and its recorded evidence in the saved capture.

## Verification

Run `hive.archive-overlay`, `hive.data-session`, `hive.incremental` and
`hive.sdk` in the matched framework. Compare overlays and frozen
captures byte for byte with independently rebuilt files. Exercise
boundary edits, shared segments, overlapping inputs, unchanged derived
slices, stale selections, failed batches, reentrant callbacks, bounded
history, scratch evidence, existing destinations and SDK-only imports.
