# Follow observed operands of a calculated argument

**Status** Accepted December 28, 2026, with NIL-0258 and NIL-0259.

## Problem

A [forwarding trace](0030-forwarded-arguments.md) ends at a calculation.
When a drawing helper computes a row from two inputs, both are possible
sources. Following both static edges can implicate an unchanged width.
Replaying the helper could repeat side effects or sample a later frame.

## Decision

Opt in with `probe_arithmetic=True` on a streaming caller probe at
depth 2 through 8, or `--arithmetic` on both sides of a nested visit
comparison. Require acknowledgement by the watcher and interpreter.
Only intermediate graph sites have evidence. The outermost observed
caller supplies a location, so choose another level to inspect it.

Plan at most 32 nodes per site in breadth-first order from calculated
arguments. Follow binary +, -, *, /, %, mod, <<, >>, &, | and ^ and
unary - and ~. Treat other computed inputs as opaque. Cache the plan
for the accepted graph revision. For each activation the private watcher
filters at most 64 visible numeric bindings per site and fingerprints
only the planned values. Never evaluate the guest operation again.

Use `nil.visits.v4` for this mode alone. Keep v3 paths and add a
`calculation_table` aligned with the caller dictionary. Its rows hold
node IDs and definition digests, with null for parameters. Per frame,
store SHA-256 digests of numeric JSON in first-use order, up to 262,144
distinct numbers. Base64-encode this pool and a column of big-endian
four-byte indices in visit, activation and plan order. Zero marks
missing evidence. Keep the 64 MiB reference limit.

For a retained difference, match the before and after fingerprints
of the calculated argument against the downstream observation. Walk
only changed, observed inputs of identical instructions. Return one
shortest path per changed source within that expression. A changed
definition ends its path. A parameter can continue through another
caller's argument. Bound branching to 128 operand entries per
explanation. Preserve verified paths with partial status when evidence
runs out, an operation is opaque or a value fails to match.

## Tradeoffs

This adds private socket traffic, hashing and storage. Pooling saves
space when numbers repeat. Keep references private because small
numeric inputs can be guessed from fingerprints. Observed changes
explain value flow without establishing a unique cause. Compensating
changes that leave a visit unchanged do not create a difference.

## Verification

Run [forward.py](../../samples/host/forward.py) with and without
`--arithmetic`. In arithmetic mode check operand 2 at the addition
in `step`, the Ny line and restoration of all 15 visits. Run
`hive.visit-arithmetic`, `hive.visit-paths`, `hive.visit-causes`,
`hive.live-wire` and `hive.live-rerun` in the matching framework.
Check shared operands, two changing inputs, edited definitions,
nested activations, missing values, numeric types, malformed pools,
relocation and replay with the original lower-depth modes.
