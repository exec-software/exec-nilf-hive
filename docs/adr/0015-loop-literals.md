# Bind implicit scalar literals before a hot loop

**Status** Accepted December 28, 2026, as part of NIL-0218.

## Problem

Stillwater visits 340 water flecks per tick. Reusing a literal visible
inside one iteration still executes the binding on every visit. Manually
lifting operands from nested helpers obscures the expressions they tune.

## Decision

Offer `@loop(hoist_literals=True)` and the same keyword on `Graph.loop`.
During the single trace, record implicit integer and Boolean operands in
a prefix emitted immediately before the outermost opted-in loop. Key the
pool by exact opcode and encoding. Reuse visible function-wide bindings
first when sharing is enabled. Discard the pool when leaving the loop,
including on failure. Nested regions can use the prefix, but the cache
never supplies a handle to subsequent code.

Reserve IDs and capture the first origin at the point of use. Preserve
the effect chain and leave explicit literals, subclasses, floats, text,
calls and arithmetic in place. Existing graphs opt in individually and
need no change to the stream or VM.

## Tradeoffs

A skipped branch or an early exit can now pay for unused bindings.
Constants live longer and one edit can affect many consumers. Use
`current()(value)` for an independent tuning point. Regenerate maps and
measure representative workloads before enabling this option.

## Verification

Run the parent framework's `hive.hoisted-literals` and
`hive.shared-literals` tests. Check unchanged default bytes, distinct
Boolean and integer keys, sibling and nested scopes, failed traces,
locations and explicit edits. Compare strict text and binary execution
and native output where available. Replay Stillwater's warm motion window
and compare all ordered strokes across a full loop.
