# Resolve related outputs in the coordinates of each asset

**Status** Accepted January 1, 2027.

## Problem

A reverse writer query returns byte intervals. At a breakpoint I may
know a sound sample but need the line of text and visible pixels created
from the same event. Byte offsets alone make every client repeat the
work of indexing Unicode, decoding channel order and handling row padding.
It should also be possible to derive another track from a saved run
without acquiring a new set of visits.

## Decision

Give an open asset a reverse lookup, `at(offset, kind)`. Return the
ordinary typed selection containing that byte, including in the middle
of a scalar. A valid byte in a header, text signature, line break,
record prefix or alignment gap has no scalar. Invalid offsets, formats
and malformed layouts raise. Use the existing format parsers, sparse
Unicode checkpoints, fixed-width arithmetic and ordered frame offsets.
For text, decode at most a stride of a previously indexed block to
count complete preceding scalars. Index new blocks only as needed.

`Provenance.related` traces a typed selection, retaining partial and
unknown paths. Collect distinct (stream, frame, hit) identities and
walk recorded edges in dependency order once for their union. A derived
interval participates if its declared source intersects a known effect.
Return each matching edge once. An unknown selection has no effects.
Use `outputs` to isolate one writer. Apply the existing 4,096 result and
64 MiB logical range limits to each direction of the query.

Interpret an output only when the caller supplies its format. A packed
layout here starts at byte zero. Report the containing scalar and byte
within it at each inclusive endpoint. Use null for gaps and keep the
original exact span. Do not expand a partial write to a whole sample
or assume contiguous pixels across padded rows.

`fork` copies the builder's lists, bindings and budget counters. It
borrows the parent's indexed views and immutable evidence through save.
The original stays pinned and read-only. Saving rechecks asset contents,
overlap, dependency depth, cycles and size under the existing HVP1 rules.
There is no wire change. A new file stands alone and its root must be
approved separately.

## Tradeoffs

A visit can have many independent effects. Common authorship cannot
establish that one effect caused another. The caller chooses the asset
interpretation and the host establishes the recorded relationships.
Text lookup near the end of an unseen file can require a prefix scan.
Coordinates add optional work and output size. Borrowing avoids eager
copies while requiring the parent to stay open. New captures still
contain private source and observations.

## Verification

Run the matched framework tests `hive.asset-coordinates`,
`hive.reverse-text` and `hive.provenance`. Check every byte of small
fixtures, both byte orders, split scalars, frame markers, row padding,
mixed writers, intersecting effects, unknown endpoints and an independent
child root. Repeat a cross-track query with only the sealed SDK ZIP.
