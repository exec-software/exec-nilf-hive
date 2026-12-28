# Emit complete fixed-width records into an existing buffer

**Status** Accepted December 28, 2026, as part of NIL-0212.

## Problem

Stillwater passes visible spans from Hivemind to a Ny canvas as four
consecutive integers. Handwritten code repeated the capacity check,
individual offsets and cursor updates. Checking the sum of a supplied
cursor and a record width can overflow before the check runs.

## Decision

Trace `writer(out, layout("i32", "i32", "i32", "rgb"), start=at)` inside
a graph. The caller supplies an `array<i32>`. A layout is immutable and
reusable. The writer and its cursor belong to the creating graph region.
The optional starting cursor counts elements, including any existing
prefix, and must align to the record width.

The builder validates arity, graph ownership and literal fields before
emitting instructions. For each `emit`, the graph checks the current
capacity, remaining signed cursor range, and symbolic field ranges before
the first store. RGB is a packed integer from zero to 0xFFFFFF. The writer
advances `used` only after storing a complete record. A malformed cursor,
insufficient capacity or invalid runtime field sets `used` to -1. Further
emissions preserve that failure and the existing contents.

## Tradeoffs

Graph v1 needs only a scalar cell, comparisons, branches and indexed
stores. Each emission adds range checks and a length query, so a resized
buffer is checked again. No per-record object or temporary array is
allocated. Preflight covers one record in the existing effect chain. It
cannot undo earlier records or side effects used to compute arguments.
Callers still own the array and must coordinate concurrent accesses.

## Verification

Run the framework's `hive.writer` test. Check the assembler round trip,
strict-bounds text and binary execution and, with LLVM enabled, native
output. The cases include stale or unaligned cursors, invalid RGB, wide
integers, empty buffers, partial tails, repeated writes after failure,
changing length, escaped graph values and deferred diagnostics. Verify
Stillwater's motion graph with its five stills and 300 animation ticks.
