# Build editable Hivemind source inside NIL

**Status** Accepted December 29, 2026, with NIL-0269.

## Problem

The host builder can generate a kernel, but a program running on the
VM or as native code needs to emit the same source independently.
A Python callback alone also cannot define a cleanup action that will
run when a NIL function later exits through a fault.

## Decision

Provide [three equivalent authors](../../samples/authoring/README.md).
Each obtains input names from a checked declaration and creates graph
values through `nil.std.hive`. Arithmetic on those records calls the
standard library. All three authors serialize the original and edited
graph in NIL. Keep the binary Hivemind author alongside its generator.

Use existing annotation records for signature accessors, decorators and
operator declarations. In the tree builder, `hvb.close_over` encodes a
call with named captures and a typed lambda. `hvb.managed` encodes a
local initializer. The graph builder's `with managed(value, release)`
emits a protected region and cleanup through the graph's existing
attempt operation. The acquired value is evaluated before the region.
Return from inside it with `ret(value)`.

Share the trace rollback code with counted loops. An exception while
tracing restores the effect chain, loop exits, literals, source locations
and return state. Consumed IDs stay retired. Synchronous release callbacks
trace ordinary guest instructions. A Python exception cannot undo host
side effects or an acquisition already emitted before the block.

## Tradeoffs

Graph v1 and existing opcodes suffice. Compiler support is required for
the new annotation and tree forms. The NIL writer currently targets
bounded homogeneous integer kernels. General graphs, including the full
drawing program, retain the existing host builder.

## Verification

Run the framework tests `hive.authoring`, `nilstd.hive`, `nil.authoring`,
`nil.local-closures`, `nil.record-operators` and `hive.spans`.
Regenerate the binary author and compare the bytes. Compile all three
authors on each enabled route. A Ny caller and Matrix relay must read
12 and 42 from their generated graphs.
