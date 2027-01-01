# Project moving ranges and their current owners in one revision

**Status** Accepted January 1, 2027.

## Problem

A drawing command can move a run of pixels. Its old position may reveal
an earlier command or the background. Its new position can be hidden.
Two commands can paint the same color. Neither a static dependency map
nor a comparison of the final bytes tells us which command is visible.
A host updating pixels separately from the other tracks could expose
inconsistent values or leave undo pointing at the wrong writer.

## Decision

Extend [data sessions](0054-data-sessions.md) with optional terminal
projections. Each projection names an existing fixed-size output template,
a fresh destination, one session source slot and a deterministic host
callback. On first use, pass the template and the initial source twice.
Require that this establishes a map without changing the template bytes.
Afterward call only when the source content changes.

The callback receives the prior output, prior input and next input as
views. It returns two iterables.

- Disjoint fixed-size byte edits describe the work needed to update the
  existing output. Identical bytes may be included.
- A complete replacement map of output offset, output length, source
  offset and source length describes the current visible dependencies.
  Sort and check these ranges independently of the edits. Outputs cannot
  overlap. A missing mapping removes attribution at that location.

A projection never supplies a VM visit. Map each span to the current
source binding. An identical recording may carry different evidence.
A scratch source remains unobserved. Validate and commit all fixed and
moving targets together. Restore the checked bytes and map on undo and
redo without running a callback. Freeze uses ordinary HVP1 edges.

Keep compact four-integer coordinates in the bounded history. Cache
checked edges only for the active map, keyed by both asset names, both
sizes and all four coordinates. Charge the same index bytes even when
an edge is reused. Recompile when ownership changes, even for a frame
whose pixels are unchanged.

## Tradeoffs

The host must supply a valid baseline and account for clipping, overdraw,
background and all old and new destinations. These semantics cannot be
inferred from an arbitrary byte buffer. Only one input slot per terminal
projection is supported. For multiple independent inputs, changes of
size or downstream dependencies on moving outputs, build a new layout.

Projection edits follow the archive batch limits. Each mapping interval
is at most 8 MiB per side. All active edges share the capture limits of
65,536 entries and an 8 MiB index budget. History coordinates use 16
bytes per range in addition to the session's logical slot budget.
A full visibility pass can still cost more than the byte edits.

## Verification

Run `hive.data-session` and `hive.provenance` in the matched framework.
Check same-color ownership changes, gaps, same-content rebinding, failed
callbacks, stale requests, overlapping writes, retained redo, cached
index limits and sealed SDK publication. In Stillwater compare every
frame against an independent background-plus-commands render and verify
the visible record, cue, samples and visit after moving and undoing.
