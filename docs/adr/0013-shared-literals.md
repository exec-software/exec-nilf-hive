# Share visible integer and Boolean literals on request

**Status** Accepted December 28, 2026, as part of NIL-0217.

## Problem

Stillwater's drawing loop emits many checked records. Each field check
introduced its own range bounds and Boolean defaults. Repeated literals
cost graph bytes and VM instructions. Sharing them by default would also
change existing graph IDs and the effect of editing a single constant.

## Decision

Enable sharing per function with `@fn(share_literals=True)` or the same
option on `Graph`. Preserve the option for deferred builders. Index
implicit integers and Booleans by their graph opcode and exact encoded
payload. Reuse an earlier node only when the function's active ID set
still contains it. IDs are never recycled. A sibling cannot observe
definitions from a closed arm. No computations move across a branch,
effect, loop boundary or fault handler.

Explicit `current()(value)` and `graph(value)` always emit a fresh node.
They neither consume nor populate the index. Floats and text remain
independent. Leave the graph format and default output unchanged.

## Tradeoffs

The additional host table grows with the number of distinct literal
encodings. Shared operands have one source location and can have many
consumers. An edit to that location changes every use. Inspect users
and create explicit literals for independently tuned parameters. Enabling
sharing can renumber subsequent operations, so regenerate origin maps.

## Verification

Run the parent project's `hive.shared-literals` test for byte parity when
disabled, Boolean and integer separation, region visibility, assembler
round trips, deferred tracing and independent edits. Compare the strict
text and binary VMs and the LLVM native backend. In Stillwater, compare
shared and separate literals over identical warm ticks, then verify the
native stroke stream and a short buffer that cannot hold a full record.
