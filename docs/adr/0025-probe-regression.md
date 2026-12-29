# Replay executed graph probes

**Status** Accepted December 28, 2026, as part of NIL-0248.

## Problem

Stillwater compared live debugger stops across SDK builds. Repeating
that work in another project required rebuilding the graph inventory,
binding source files and deciding which observations to compare. An
output test alone misses changes to the inputs of a computation.

## Decision

Provide `capture_probes` and `compare_probes` on the SDK, with
`nilprofile --regress` and `python3 -m hive.regress` for scripts. The
CLI warms up once, then optionally checkpoints named mutable globals.
Discover executed nodes in an unprobed run. Replay once per selected
site and inspect its first stop. Check the output, revision, graph
digests, exit code and execution counts against the discovery run.
Reject partial captures. Allow unavailable branch inputs by default.

Pass the resolved entry directory to the private session peer. Bind
probes from the current profile and save entry-relative file names.
Never use a reference to select guest files. Key `nil.probes.v1`
records by file, function and node ID. Compare typed values, graph
identity, source locations, stdout and exit code across runs. Keep
instruction counts for analysis. Ignore physical addresses, timing
and run or generation numbers when matching two complete captures.

## Tradeoffs

The work scales with the number of selected sites. A function filter
and a hard site budget keep it bounded. One stop per site cannot
describe every loop iteration. Only checkpointed state resets and
external effects repeat. Detailed reports contain guest data. The
CLI defaults to counts, creates private references exclusively and
checks the reference before launching the guest.

## Verification

Run `hive.probe-regression` in the framework suite. In `samples/host`,
run `python3 check_inputs.py` with the SDK environment set. Both calls
print 12. Verify that node 4 changes and that restoring the Ny caller
matches the original report in generation three. Follow the
[CLI example](../../README.md#compare-graph-probes) across SDK builds.
