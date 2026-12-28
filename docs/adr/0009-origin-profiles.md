# Attribute live frame costs to generator lines

**Status** Accepted December 28, 2026, as part of NIL-0216.

## Problem

A Python helper can emit many graph nodes on one line. Editing the
generator can renumber them or reuse their IDs for different work.
Matching a saved map to a running program by filename alone could
silently assign a frame's costs to the wrong line.

## Decision

Include `graph_digests` in full live profiles for measured HVB files
resolved against the checked build snapshot. Use the same filenames as
the profile rows. Omit ambiguous names when different checked graphs
share one display path. The anonymous summary remains unchanged.

Accept `origins={"scene.hvb": bound_map}` in a profiled live session or
offline `FrameWindow`. A tuple of maps for one file can cover several
revisions. Select by exact file and digest before looking up node IDs.
Reject duplicate maps for the same file and digest. A missing or stale
digest on a requested file invalidates only the origin view for windows
that include that frame. Other files and unmapped nodes contribute to
`unattributed`.

For `group="origin"`, sum additive counters by graph file, graph function,
generator path, helper and one-based line. Count each site once at the
innermost location. For `group="helper"`, sum over lines before comparing
per-frame means. This keeps costs comparable after lines move and
combines same-named helpers (including lambdas) within a generator path
and graph function. Use the line view to separate them. Charge
the additional groups and UTF-8 names against the existing history
limits. Keep the maps in the host and omit generator details from the
raw frame so saved captures can be joined with matching maps later.

## Tradeoffs

Tracing and attribution are optional. An origin index uses extra host
memory and can shorten the retained window. Moving the generator line
changes its identity. Several callers can share one helper location.
An exact graph digest identifies the emitted bytes but cannot distinguish
two generators producing identical bytes. Choose one map for that case.

## Verification

Run the framework's `hive.frame-window` and `hive.live-profile` suites.
Check a live allocation increasing from four to twenty bytes on one
generator line, then reload an unknown revision and restore the first
one. Check saved capture replay, colliding display paths, renumbered
nodes, missed budgets, stale maps and history limits.
