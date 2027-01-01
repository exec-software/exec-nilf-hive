# Check byte literals and name graph operators

**Status** Accepted December 31, 2026.

## Problem

Building a ledger and embedding test images required hand-encoding
import flags, looking up comparison token numbers and casting every
byte separately. A second problem appeared when a graph computed an
unwrap before testing whether a read succeeded.

## Decision

Expose independent keyword-only booleans on
`link(module, public=False, glob=False)`. The public flag precedes the
module path and the glob flag follows it. The default bytes stay the same.

For `g.array(*payload, kind="u8")`, check every plain integer against
0 through 255 before emitting any casts. Require explicit graph values
to belong to the current region and preserve their types for the compiler.
A Boolean cannot silently become a byte. Use the existing graph v1 cast
operation and retain implicit literal sharing when enabled.

Give the graph builder and editor a common operator table. For example,
`g.binary(EQ, a, b)` uses the same token as `a == b` and the editor's
`Binary("==", left_id, right_id)`. Passing the resulting value to
`g(...)` directs the author to use the handle directly. Document that
`select` evaluates both arms and `choose` guards work built inside
its callbacks.

## Tradeoffs

A byte literal still costs a cast instruction. Use a file or another
runtime input for large payloads. The builder checks host literals,
while NIL checks the element types of computed values. Public imports
and glob imports can widen name visibility, so each requires an explicit
choice. No graph encoding or lookup rules change.

## Verification

Run the matching framework tests with
`ctest --test-dir .execute/djinn-void/cmake -R '^hive[.](graph-operators|choices|data-graph)$' --output-on-failure`.
Check all four flag combinations against a Ny helper, compare a byte
literal array with explicit casts, and reject a bad element without
changing the graph. Inspect and edit an operator, then run the guarded
division and pinned image samples.
