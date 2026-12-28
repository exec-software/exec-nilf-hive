# Trace graph bodies after their helpers are declared

**Status** Accepted December 28, 2026, as part of NIL-0212.

## Problem

Stillwater shares the sail geometry between a still image and an animation.
Extracting the shape into a helper below its first caller failed during
decoration. Python had yet to bind the helper. Drawing functions can also
call each other, so rearranging declarations cannot resolve every case.

## Decision

Keep eager `@fn` as the default. With `@fn(defer=True)`, inspect the
signature when declaring the function and trace its body when `bytes()`
or `unit()` first needs the graph. An unannotated result requires tracing
the callee to distinguish a value call from a void invocation. Explicit
results, including `-> None`, permit recursive calls without entering the
callee. Annotate recursive results and define helpers before the first
materialization.

Each declaration caches its own successful trace. An unsuccessful trace
can be retried with a fresh graph. The caller's graph is restored even
when tracing a dependency fails. `unit()` emits only the declarations
supplied, in their supplied order. No module registry or graph encoding
change is needed.

A deferred body failure raises `TraceError` with the original exception
as its cause. Its JSON-compatible `diagnostic` identifies the graph, host
helper, operation, file and line when available. A failed name lookup
also identifies the missing symbol. These are authoring locations. A
failed operation may have no emitted node ID.

## Tradeoffs

A deferred body observes its Python bindings at trace time. Rebuild the
declaration to pick up subsequent changes. The first call from an eager
body can trigger result inference before a later helper is available.
Use an explicit return annotation or defer the caller too. As with eager
graphs, only trace trusted Python code.

## Verification

Run the framework's `hive.deferred` test. It checks equivalent eager and
deferred bytes, forward calls, references, generics, recursion, successful
trace reuse, failure locations and retry. The generated program must
round-trip and produce the same output on the text and binary VM routes
and on the native route when LLVM is enabled.
