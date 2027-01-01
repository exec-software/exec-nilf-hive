# Recompute fixed-layout derived ranges from recorded inputs

**Status** Accepted January 1, 2027.

## Problem

A writer query tells a debugger which assets share a visit. Updating
the data is a different question. An edit can affect one command out
of hundreds, a transform can discard the edited field, and equal output
bytes may have a new writer. Replaying every transform or retaining the
old writer for reused output both give poor results.

## Decision

Keep HVP1 unchanged. A host maps old source names to replacement assets
in the same verified capture or open builder. Each requested target has
a fresh destination and a deterministic host callable from one source
interval to fixed-length bytes. The host warrants that layout, transform
and dependencies still hold and that uncovered bytes are constants.
A capture never supplies executable code or a path to a callable.

Validate all selected targets in dependency order. Require an explicit
source or intermediate target for each edge. Refuse direct VM writes as
targets because only a recorder can provide new observation evidence.
Compare each distinct source interval once. Skip identical segment
identities and inspect exact intersecting bytes in different segments.
The read-only plan follows possible changes through interval intersections.
Its totals are complete even when the global detail limit truncates spans.

For execution, read the actual intermediate interval before invoking
a downstream transform. Skip it if all the bytes it reads are unchanged.
Batch disjoint edits using `DataArchive.replace_many`. Verify each
original segment during the write and encode a changed logical segment
only once. Reuse the original view when no bytes change. Always rebind
every new output edge to the replacement source, including reused bytes.
Keep temporary archives private through the context and release them on
exit. Save the independent child to a fresh path while all views are open.

## Limits and tradeoffs

A target may have multiple edges. One edge has one input range and
one output range. Require equal total source sizes, at most 8 MiB per
range and 64 MiB summed input plus output dependency lengths per
operation, in addition to capture limits. Planning reports at most
4,096 details. Standalone archive batches allow 65,536 disjoint edits
of at most 8 MiB each and 64 MiB of replacement bytes in total.

A bounded plan uses approved indexes and verifies only payloads it
reads. Use `verify` for full validation. Saving a child still streams
the complete self-contained capture and checks all embedded assets.
Reducing transform calls need not reduce end-to-end publication time.
Access to the approved root and trust in the original recorder and
host transforms remain necessary. Callbacks should have no side effects.

Equal lengths cannot establish equal semantics. If a schema, coordinate
mapping, encoder, header or variable-width field changes, derive a fresh
layout. In particular a moving stroke can expose previously hidden data
outside its original final pixel range. The host must account for both
footprints and overdraw.

## Verification

Run `hive.incremental`, `hive.archive-edits`, `hive.provenance` and
`hive.sdk` in the matched framework. Compare full and incremental files,
including roots and writer paths. Exercise repeated segment identities,
edits spanning boundaries, covered and adjacent ranges, unchanged
intermediate slices, missing inputs, duplicate names, callback failures,
bounded plans, unmodified corrupt segments and existing destinations.
Reopen an old capture using just the SDK ZIP and run the plan without a VM.
