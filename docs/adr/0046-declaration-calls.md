# Use declarations as graph call targets

**Status** Accepted December 31, 2026.

## Problem

An author called a completed helper graph while building a different
function. The attempted instruction went into the helper and failed
after its return. A separate mistake in a late argument could leave
a literal behind in the caller, shifting subsequent operation IDs.

## Decision

Accept a Graph, a traced or deferred function, or an imported function
declaration wherever the graph call builder takes a target name.
Extract the declared symbol without tracing the body. Snapshot mutable
name buffers. Keep operands local to the caller. An inline test emits
through `current()`. Accept Graph declarations in `unit` and reject a
second declared main when constructing a scratchpad.

Prepare the target, receiver, metadata and operands before binding
implicit literals. Keep the original emission order, including named
arguments before a variadic tail. Allow either positional operands or
`args=` with a list or tuple on `apply`. Preserve arbitrary named NIL
parameters on `call` and `invoke`, including one called `args`.

## Tradeoffs

The caller remains responsible for including declarations and imports.
Object references encode ordinary names and cannot disambiguate two
declarations with the same name. Preparation needs temporary storage
bounded by the existing 4,096 argument limit. Python expressions that
already executed before a call cannot be rolled back.

## Verification

Run the framework's `hive.author-calls`, `hive.deferred`, `hive.scratchpad`
and `hive.sdk` tests. Compare named and declaration calls byte for byte.
Check that failed calls leave the next ID, effect and shared literals
intact. Exercise a co-located test on the VM and native backend.
