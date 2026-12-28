# Connect generated graph nodes to their builders

**Status** Accepted December 28, 2026, as part of NIL-0216.

## Problem

A node ID identifies a value in a specific graph. Regenerating the
graph can move that value to a new ID. An agent investigating a hot
operation or a diagnostic needs to know which helper emitted it, and
often which invocation of that helper to edit.

## Decision

Use a single-use, context-local `trace_origins(root=..., depth=4)` around
trusted graph construction and serialization. Track only project-relative
paths, one-based lines and helper names. Limit stacks to eight locations,
omit SDK internals and release frame references immediately. Omit
parameters and synthesized returns without a builder location. Bind
the collected IDs to a Source snapshot by comparing whole encoded
declarations. Reject ambiguous matches and untraced functions unless
the caller explicitly selects a subset.

An `OriginMap` supports both node lookup and paginated reverse lookup.
It can be saved to a new private JSON file with a shared stack table.
On load, check the schema, the SHA-256 digest of the entire HVB file,
locations, function names, IDs and table indexes. Never load Python from
a map. The optional sidecar leaves graph v1, source IDs and normal
compilation unchanged.

## Tradeoffs

Tracing adds host stack walks and retains locations until binding.
Builders need Python frame introspection. A map can expose relative
project paths and function names, so distribution is opt-in. Sidecars
over 16 MiB are refused. The digest identifies the graph only. It cannot
authenticate a map or tell that a comment moved lines in a builder.
Regenerate the map after editing Python even if the graph is unchanged.
For two builders that emit identical bytes, trace each in its own scope.

## Verification

Run `hive.origins`, `hive.origin-queries`, `hive.frame-window`,
`hive.live-profile` and `hive.sdk` in the parent. Compare bytes
with tracing disabled, inspect repeated helper calls, and check copied
contexts, deferred functions, tests, raw graphs and writer expansions.
Replay saved maps after moving the source. Reject mismatched snapshots
and malformed locations before returning results.
