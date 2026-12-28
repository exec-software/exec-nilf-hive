# Locate the builders behind graph queries

**Status** Accepted December 28, 2026, as part of NIL-0216.

## Problem

A debugger stop identifies a graph instruction by its byte location.
An eager-call review points to two instructions, the call and the select
that consumes its result. These can come from different helpers. A node
ID alone cannot identify the right Python location across regenerations.

## Decision

Accept `--origins MAP` on read-only node, slice and eager-call queries.
Load the map against the exact HVB snapshot being queried. Reject a
mismatch even when the requested function and node ID still exist.
Treat the recorded paths as data. Queries never read the referenced
Python files or run the builder.

For a node queried by function and ID, `--line` or `--offset`, add
`origin` with its recorded location and helper chain or JSON null.
For slices, preserve compact node rows and add `origins` keyed by
decimal node ID strings. Include only mapped nodes in the returned
slice. For each returned eager-call row, look up `origin` for the call
and `select_origin` for the select independently. Either may be null.

## Tradeoffs

Loading and checking a sidecar adds work to a query. Keeping the flag
optional preserves the existing JSON and avoids that cost by default.
Parameters, implicit returns and untraced declarations may have no
location. A map identifies the generator at trace time. The project
files may since have changed. Edits and comparisons can involve more
than one snapshot, so the CLI rejects the flag for those operations.

## Verification

Run the parent project's `hive.origin-queries`, `hive.slice` and
`hive.eager-calls` tests. Compare the original JSON byte for byte
without the flag. With a partial map, check both node addressing modes,
bounded slices and paged calls from different functions. Verify that
a changed snapshot fails and that listing, diff and edit attempts with
the flag leave the source and map intact.
