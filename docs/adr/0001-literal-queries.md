# Find graph literals by exact encoded value

**Status** Accepted December 28, 2026, as part of NIL-0211.

## Problem

Stillwater's live verifier edits constants in regenerated graph functions.
To locate one constant, the verifier inspected individual integer nodes.
Each inspection rebuilt the list of consumers by scanning the function.
This repeated work grew quadratically in functions with many literals.
Using an old ID after regeneration could also change the wrong operation.

## Decision

Add `Source.literal_ids(function, value)` and
`Source.edit_literal(function, old, new)`. Compare each literal's opcode
and canonical payload in the indexed snapshot, skipping the variable-width
ID. Return matches in wire order. A unique match can go through the existing
checked editor, which preserves the ID and leaves publication to the caller.
Reject absent and ambiguous edits before invoking the compiler.

Expose integer lookup through `python3 -m hive FILE FUNCTION --find-int N`.
Return up to 32 matching IDs by default, plus the total and pagination state.
Keep arbitrary byte queries in the Python API to avoid shell encoding.

The source package includes this record. Its review workflow checks the
Hivemind manifest and version so this unit can be verified independently.

## Tradeoffs

Each query visits the function once. This avoids maintaining another index
across snapshot edits. Numeric matches are type-specific and signed floating
zeros differ. A reused constant requires the caller to select an ID.

## Verification

From a framework checkout with its matching SDK selected, run
`python3 -m hive hive/samples/04-multiply.hvb main --find-int 7` and
confirm that only ID 2 matches. Repeat with `--limit 0` and check that the
result contains no IDs and still reports one match. Run the Python example
in the README and check that the original file remains unchanged. Exercise
duplicate and missing values, raw bytes, both signs of zero and a replacement
whose encoded width changes. Run `./djinn package --project hive` from the
framework root after recording the component pin.
