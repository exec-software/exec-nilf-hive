# Stream large binary assets through an index of byte graphs

**Status** Accepted December 31, 2026.

## Problem

A video, audio recording or application bundle may exceed the 8 MiB
HVD1 limit. A byte probe needs an address and an approved revision.
It should be possible to recover the original file without running its
contents or selecting a media codec.

## Decision

Add `hive.archive`. A single inert HVA1 file stores a bounded index and
ordered payloads. Each payload is an ordinary kind 1 HVD1 graph.
An offset first selects a 1 MiB segment, then a 4096-byte page within
that segment. Only the last segment may be short. Empty input has a
header and no edges. Cap the index at 65,536 edges, or 64 GiB of logical
data. The host streams payloads using a fixed segment size.

| Region | Encoding |
| --- | --- |
| Header | ASCII `HVA1` followed by the logical byte length as little-endian u64 |
| Edges | One little-endian u32 encoded length and 32 raw SHA-256 bytes per logical segment, rounded up |
| Payloads | Each distinct HVD1 encoding exactly once, ordered by first reference |

The edge digest covers the complete encoded HVD1 leaf. The root digest
covers the header and all edges in order. Repeated references must
agree on both encoded and logical length. Derive physical offsets from
the table, check the file length and require the referenced bytes to
match the edge digest, HVD1 layout, kind and logical length before use.
There are no embedded file paths, external references or executable
operations.

Inspect and diff operate on index identities. A range read checks the
segments it touches. Full verification checks all segments and returns
the SHA-256 of the original logical bytes. Publish complete files through
a temporary sibling and an exclusive link. A replacement changes 1 byte
through 8 MiB without shifting offsets. Write a fresh archive, carrying
unchanged verified leaves forward and re-encoding only affected ones.

For live replay, the host accepts two independently supplied roots,
selects the same logical segment in each and stages the two leaves.
The shared Ny byte reader checks each HVD1 leaf pin in one fixed VM
program. Probe the first revision, the second under the stale pin, the
approved second revision and the first revision again.

## Tradeoffs

The index costs 36 bytes per segment plus 12 bytes. Each HVD1 leaf
also has a header and page references. Repeated pages share storage
within a segment. Identical segments can share storage across the file.
Compressed inputs may grow. A snapshot edit writes a complete new file.
The host should budget for the declared logical length when exporting
and use a stable source while packing.

A root digest needs a trusted origin. It commits to the referenced
bytes but grants no execution rights or assurance that a file is safe.
Keep it separate from untrusted data. The logical SHA-256, root SHA-256
and whole-container SHA-256 have different meanings. Media timestamps,
samples and keyframes require a separate decoder or view.

## Verification

Run `hive.data-archive` and `hive.data-graph` in the matched framework.
Compare a hand-built index, repeated leaves, a cross-segment update,
an exact undo, empty input, partial reads, full verification, a stale
root and a damaged final leaf. Compare restored WAV and video files
byte for byte. In a single live VM check the stale pin is refused and
restoring the first snapshot recovers the initial byte.
