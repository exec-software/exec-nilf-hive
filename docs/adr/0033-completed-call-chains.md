# Follow a result through completed helper calls

**Status** Accepted December 29, 2026, with NIL-0262 and NIL-0263.

## Problem

The [single-call trace](0032-completed-calls.md) reaches the helper
that returned a drawing coordinate. If the helper itself returns a
call, the operands disappeared before the probe fired. The inner call
can swap two arguments, and the next coordinate can use the same
functions and return instructions. Replaying a call can repeat effects.

## Decision

Give completed calls their own depth. The CLI accepts `--return-depth`
with `--returns`. Python accepts `return_depth` with `probe_returns`.
Depth one remains the default. Depths two through eight require an
exact acknowledgement from the VM and the watcher. The suspended
caller limit remains independent.

For each observed CALL verify the owner, the actual RET and the
stored numeric result against the accepted revision. Retain only calls
reachable from an observed expression, including computations that
supplied its arguments. Descend through `returned.operands`. For a
changed parameter, look up its positional input at that invocation.
If that input was computed, continue in the enclosing activation. This
allows an earlier sibling call to supply a later one. Record each
crossed call site in `upstream` when unwinding through parameters.
Stop at the first unsupported or unobserved step. A different RET
and a depth limit have distinct stop reasons. Explanation quality
does not decide whether a regression occurred.

## Storage and tradeoffs

Reserve `nil.visits.v6` for the deeper modes. Record the exact depth
and nest ordered `children` in each return group. Resolve local IDs
against the immediate parent. Require agreement for repeated producer
definitions. After checking both result fingerprints, reuse the
parent's CALL column for each child's root. Append only the other
values, in depth-first order. A chain of direct forwards can therefore
share a single value index. Reject absent root values on read.

A reference can grow with the number of measured operands and paths.
Keep it private. Fingerprints of small numbers can be guessed. Retain
up to eight immediate sites and 32 completions per suspended activation.
Keep the existing limits of 32 nodes per result, 256 returned nodes
and 1,024 argument bindings per visit, 4,096 groups, 64 MiB per
reference and 128 expanded operands per explanation. Missing evidence
can leave a partial trace. No helper needs to run again.

## Verification

Run [the host example](../../samples/host/README.md) with `--chain`.
Expect the bias to pass from slot one to slot zero, one changed visit
and an exact restore in the same VM. Repeat with `--returns` to check
v5. Run the framework tests `hive.visit-chains`, `hive.visit-returns`,
`hive.live-wire` and `hive.live-rerun`. Check sibling arguments,
different return paths, truncated traces, invalid references, recursive
calls, relocated Ny and Matrix hosts, and edits to an inner helper.
