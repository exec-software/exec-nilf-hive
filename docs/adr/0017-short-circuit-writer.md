# Stop validating a drawing record at the first failed check

**Status** Accepted December 28, 2026, as part of NIL-0227.

## Problem

Stillwater's checked span writer prepares a cursor and emits four fields
for each visible run. The generator profile attributed about 36,110 VM
instructions per tick to selections in cursor and record validation.
The original graph computes each predicate even after a previous failure.
Invalid records must still leave the output untouched, including near
the signed cursor limit and after buffer resizing.

## Decision

Offer `writer(out, shape, start=at, short_circuit=True)`. Keep host-side
argument and literal validation. Use one single-pass graph loop for each
dynamic start or record preflight. Every failed guard exits that loop.
The cursor starts at -1 during validation. Store a valid start or advance
after all fields have been written. The successful path exits explicitly.
The loop gives many checks one exit without nesting a branch per field.

For power-of-two widths, keeping the allowed nonnegative i32 bits and
clearing the alignment bits must leave the original start unchanged.
Other widths check the signed range and divisibility separately. Compare
the start to the current array length. Before appending, subtract the
width from the cursor limit and current capacity, avoiding a wrapping
sum. A signed field must equal its conversion to i32 when compared at
the original width. A packed color must equal its low 24 bits. Store
the original fields after these checks.

## Tradeoffs

The extra control flow can cost more for short records or a different
backend. Arguments passed into `emit` have already run. Preflight cannot
undo those effects or coordinate concurrent mutations of the array.
The option changes graph IDs and cost attribution. Leave the default
unchanged and regenerate maps when opting in. No new opcode is needed.

## Verification

Run `hive.writer` in the parent framework. Compare default and explicit
false bytes. Round-trip both graph variants and compare strict text and
binary VM results and native execution. Test signed extremes, values
whose low bits would alias valid fields, non-power-of-two widths, short
tails, growing arrays and sticky failures. Replay Stillwater's 120 warm
ticks and check the ordered commands over all five full motion loops.
