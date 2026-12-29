# Author scratchpad statements in a scoped graph

**Status** Accepted December 28, 2026, as part of NIL-0240.

## Problem

Trying one operation used to require declaring an entry function and
assembling a unit. A scratchpad should also support existing imports,
module state, helpers, profiling and edits without leaving an active
graph behind after a failed experiment.

## Decision

Use `with scratchpad(*declarations) as pad` for a sequence of graph
statements. Bind a fresh graph in the same context used by `@fn` and
restore the enclosing context on every exit. Join the supplied declarations
in order with an ordinary zero-argument `main` returning `i32`. Supply a
zero result on fallthrough. Honor explicit `ret(status)` and exhaustive
returns without appending unreachable nodes. A bare `ret()` is invalid.

Expose the finished, immutable source through `bytes(pad)`. A failed
block publishes no source and can be retried with a fresh graph.
Successful pads are sealed. Keep explicit entry functions as the usual
application structure and `state` as the module storage mechanism.

Accept a sealed scratchpad as a source in `LiveBuffer`. Materialize it
through the same byte snapshot as a graph edit, so a failed or active
block cannot be published. A freeze records source, not running values.

## Tradeoffs

An explicit host scope keeps unrelated traces and node IDs separate.
The SDK emits the existing graph format, so the compiler, debugger and
live runtime see a normal entry point. A scratchpad is an executable
unit. Reusable helpers should live in a unit without an entry point.
The builder rejects a second named `main` supplied as a graph function.
The compiler checks opaque binary declarations and result types.

## Verification

Compare scratchpad bytes with an equivalent `@fn` entry, including
shared literals, mutable state and deferred helpers. Run the example in
the README and check for 42. Test early returns, exhaustive branches,
invalid void returns, nested scopes and retries after a failed trace.
Verify that implicit return nodes have no generator location, and that
editing and inspecting the graph use its ordinary `main` IDs.
