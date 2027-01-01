# Query a pinned data graph from a native Matrix program

**Status** Accepted January 1, 2027.

## Problem

When a stroke moves, the framebuffer alone cannot tell us whether a
different command now covers it. A CI worker can query a captured
session through Python. A small host may have neither a Python runtime
nor a file service. We need the same answer from all three environments.

## Decision

Write [hivepick](../../native/README.md) in Matrix. Use the existing
NIL standard library to verify a whole HVD1 leaf against its trusted
wire digest before returning bytes or a pixel. Decode up to 2,048
horizontal spans from an opaque graph. Return the index, signed tag
and byte range of the last span covering a point. Check every record,
including those behind another span. Report a gap explicitly.

Keep ownership in a separate Matrix function with a C ABI. It takes
borrowed, decoded words and dimensions, performs no I/O and retains
no state. The host establishes the graph's identity and owns the
memory. Ship both sources, the ABI header and the query contract with
the language. The framework supplies native and VM builds.

## Tradeoffs

The bounded scan favors small captures and independent verification.
It repeats validation between requests. A dense renderer can retain a
map in a live session instead. Ownership describes geometry, while a
VM visit still requires recorded provenance. Archive extraction,
session state and editing remain separate operations. The freestanding
function cannot validate the caller's storage or authenticate a graph.

## Verification

Run the framework tests `hive.native-pick` and `hive.freestanding-pick`.
Compare native and interpreter results for page boundaries, pin failures,
invalid hidden spans, gaps and overdraw. Link the exported function at
a high address, check its imports and call it with the public header.
Replay Stillwater's moving and occluded stroke through both host paths.
