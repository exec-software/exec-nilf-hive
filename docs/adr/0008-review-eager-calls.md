# Review eager graph calls and verify the scope of an edit

**Status** Accepted December 28, 2026, as part of NIL-0215.

## Problem

Stillwater blended two colors for every fleck and chose one. A profile
showed the number of calls, but locating the reason required following
users of individual nodes. Regenerating the function then changed hundreds
of node records. The live experiment needed to know whether the rest of
the module still matched the already prepared foreground.

## Decision

Expose `Source.eager_calls` and `python3 -m hive FILE [FUNCTION] --eager-calls`.
Walk uses in reverse wire order. Propagate the owning select and arm back
through same-region binary, unary and cast operations. A different use
cancels that ownership. Ignore effect tokens as data consumers. Return
call, method and applied-call results in wire order, with bounded pages
and no literal payloads. Resolve target names only on the requested page.

Expose `before.same_except(after, *names)` for exact snapshot comparison
with named graph instructions excluded. Use assembler spans, keep headers
and declaration order, and reject missing or ambiguous names. This lets
a host check a proposed edit without materializing a full node diff.

## Tradeoffs

The review is linear in graph nodes and input edges. Skipping a page
still scans uses. Crossing regions, state and other calls would require
stronger reasoning about effects and execution order. Leave those cases
out. An arm-specific value can come from a call with essential side
effects. The SDK never turns a finding into a rewrite automatically.
An exact comparison outside selected bodies cannot prove that reusing
runtime state is safe or that external dependencies stayed the same.

## Verification

Run the parent project's `hive.eager-calls` and `hive.diff` suites. Check
the two direct blends and six indirect wave calls in the old Stillwater
motion graph. Verify that the revised graph has no findings in that
function. Compare the complete native stroke stream and measure calls
over identical ticks in one VM.
