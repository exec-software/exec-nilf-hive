# Trace a changed input to the direct call that supplied it

**Status** Accepted December 28, 2026, as part of NIL-0254.

## Problem

Stillwater reaches a single drawing instruction from 40 different
call sites over three ticks. A comparison identifies frame two,
visit 293 and parameter five. Static users alone cannot identify
the call that ran. Replaying a cooperative guest changes its clock.

## Decision

Enable `probe_caller=True` only with profiling and streamed probes.
Require an acknowledgement from the watcher and VM. Resolve a direct
call against the accepted dependency snapshot. Keep the indexed
graphs with that snapshot for the duration of the revision. Use
stable function and node IDs for unambiguous positional graph calls.
Use entry-relative files and line numbers for Ny and Matrix. The
VM supplies no caller values. Unknown locations remain unknown.

Send positional producer metadata once per executed graph call site
in each run. Store one dictionary for the measurement and a Base64
column of unsigned 16-bit big-endian codes for each frame. Code zero
means unavailable. Remaining codes index the dictionary starting at
one in first-visit order. Save only the producer IDs and SHA-256
fingerprints of their immediate instruction bytes. An implicit
parameter has no instruction and uses a null fingerprint. Refuse
more than 4,096 caller sites or 128 positional arguments per site.
Keep the existing 64 MiB reference limit.

On a retained value difference, compare a fingerprint of the
callee's node IDs, operation kinds and edges. Traverse matching
data edges from the root through changed previews visible in both
runs. Return one shortest path per earliest visible producer. At
a parameter, match the same observed call site and argument count
before comparing the corresponding slot. Distinguish a new producer,
a changed instruction with a stable ID and unchanged source bytes.
Explanations do not alter visit matching, counting or retention.

## Tradeoffs

The opt-in mode adds a bounded stack inspection per hit, graph
index storage and caller metadata. Its v2 references cannot be
reconstructed from v1. These records reveal source structure and
may disclose guessable values through fingerprints. Keep them private.
Data dependence is evidence about a particular execution. It does
not prove a unique cause. Missing values, region edges and unstable
selection can make a trace partial. An unsupported call, changed
caller or graph topology must not produce a guessed argument link.
The trace crosses at most one direct call boundary.

## Verification

Run `hive.live-wire`, `hive.live-rerun`, `hive.visit-diff` and
`hive.visit-causes`. Follow the [loop example](../../README.md#explain-a-changed-graph-input).
Check a relocated Ny caller, two graph calls to the same instruction,
a changed producer with an unchanged ID, a restored generation,
malformed caller columns and a shared dependency with two paths.
Check that ordinary visit references are unchanged.
