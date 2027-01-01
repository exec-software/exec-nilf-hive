# Combine already evaluated Boolean values

**Status** Accepted December 31, 2026.

## Problem

A graph that had already evaluated several checks needed a nest of
strict selections. Stillwater's terrain helper materialized a fresh
false value every time a check ran. Short-circuit builders express a
different requirement, where a later computation can be skipped.

## Decision

Expose `all_of_values` and `any_of_values` on Graph and in traced bodies.
Check the entire list of at least two operands before binding literals.
The authoring layer checks host Booleans and graph scope. The shared
NIL checker verifies symbolic types.

Fold from the left. For AND, select `b` when `a` is true and `a` otherwise.
For OR, select `a` when true and `b` otherwise. Both occurrences of `a`
reference the same graph ID. Each extra condition adds one graph v1
selection and no synthetic literal. Keep callback-based `all_of` and
`any_of` for work that needs a guard.

## Tradeoffs

The strict helpers run every operand, including calls that may fail.
They cannot protect division or unwrapping a failed result. Regenerating
existing graphs with these helpers can change later node IDs. Use
function profiles to compare the revisions.

## Verification

Run the framework's `hive.strict-conditions`, `hive.short-circuit` and
`hive.choices` tests. Check truth tables, ordered effects, invalid inputs,
round trips and the number of selections. Compare Stillwater's seed 37
terrain frame and all named call counts before and after regeneration.
