# Follow numeric results through completed graph calls

**Status** Accepted December 28, 2026, with NIL-0260 and NIL-0261.

## Problem

An [arithmetic trace](0031-arithmetic-operands.md) can reach a call
whose result is still visible after its helper has returned. Two calls
to the same helper can supply different coordinates, or even the same
number. Neither the last return from a function nor an equal number
identifies the producer. Calling the helper again can repeat effects.

## Decision

Opt in with `probe_returns=True` on an arithmetic streaming session
at caller depth 2 through 8. On the CLI, `--returns` enables arithmetic
and requires the same nested graph probe. Both peers must acknowledge
the setting. Preserve existing modes and reference formats by default.

For each suspended intermediate activation the VM can report the last
successful completion at each of eight recent direct graph call sites.
Resolve the CALL and RET positions against the accepted build. Keep
only results consumed directly or inside observed arithmetic. Verify the
typed return word against its stored call result and the root binding
when present. The private watcher forwards fingerprints and graph IDs.
Plans may be cached within a revision. Observations belong to one visit.

An unchanged call can now lead to a `returned` record. Its `site` is
the return instruction and its `root` is the returned expression.
Check the pair of result fingerprints against the downstream value.
Follow only measured changes through identical instructions. For a
changed parameter, use its positional slot on the completed call to
resume tracing in the suspended caller. Permit one completed helper
per live level. Stop at an edited expression or keep a partial result
on missing evidence, different return sites or a value mismatch.
A changed return alone does not change the comparison verdict.

## Reference format

Use `nil.visits.v5` for this mode. Keep v4 caller paths and add
`return_table`. Each group pairs a suspended site code with an ordered
list of completed calls, their return sites, roots, positional producers
and node definitions. A frame's Base64 `returns` column stores a
big-endian two-byte group index per intermediate activation, zero for
none. Require first-use order, matching owners and full table coverage.
Limit the dictionary to 4,096 groups. Keep up to 32 nodes per result,
256 returned nodes and 1,024 positional bindings per visit.

Append each group's observed fingerprints after the owning activation's
arithmetic values in the same column. Share the per-frame numeric pool.
Use big-endian two-byte indices through 65,535 distinct fingerprints and
four bytes above that, up to 262,144. Zero marks a missing observation
and is invalid for a completed result. Retain the 64 MiB report limit
and 128-entry explanation budget. V4 always uses four-byte indices.

## Tradeoffs

Tracking returns adds host work at instruction boundaries, socket
traffic and reference space. Completed calls that are no longer retained,
unsupported results and deeper detached call trees can leave a partial
trace. This records dependencies and cannot establish a unique cause.
Keep references private. Source identities and fingerprints of small
values can disclose guest information.

## Verification

Run [the example](../../samples/host/forward.py) with `--returns`.
Expect the first of two calls to supply the change, followed by the Ny
caller at line 9. Restore all 15 visits in the same VM. Run
`hive.visit-returns`, `hive.visit-arithmetic`, `hive.live-rerun` and
`hive.live-wire`. Cover equal results at distinct sites, changed return
paths, a direct parameter return, an edited operator, arithmetic on
both sides, short-index promotion, missing observations, invalid
references and relocated Ny and Matrix callers.
