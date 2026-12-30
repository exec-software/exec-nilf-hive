# Edit a set of graph bodies and restore a subset

**Status** Accepted December 30, 2026.

## Problem

Stillwater has two copies of its renderer. Trying a new palette and a new
sky meant rebuilding and checking each module twice. Restoring an entire
snapshot also removed unrelated changes. An agent comparing two edits
needs to try each independently without recreating its working copy.

## Decision

`Source.replace_graphs` takes a nonempty mapping of function names to
complete declarations or builders. Resolve every span in the starting
snapshot, apply the edits in source order and check the resulting module
once. Account for the size change of each preceding declaration. Require
each replacement to occupy exactly one declared span and retain the
original signature, proofs and tests. The single-graph API delegates
to this path.

`LiveBuffer.replace_graphs` accepts one such mapping per project file.
`LiveBuffer.restore_graphs` takes a retained generation and a list or tuple
of names per file. It reads those declarations from immutable history
and checks them against the **current** module. Both operations stage
all candidates before submitting one existing `push_many` transaction.
A local check failure leaves the draft and history intact. A subsequent
VM rejection retains the private draft under the usual live contract.
Repair or restore a rejected draft before issuing more graph edits.

The command line can copy selected graphs from a second source using
`--copy-graphs SOURCE NAME ...`. This lets a profiler hold the rest of
the scene fixed while comparing historical implementations. Use the
same dry run, sibling output and explicit in-place modes as node edits.

## Tradeoffs

Checking per module still costs one compiler analysis per target file in
addition to the live build. Public interfaces must stay compatible. Use a
whole project edit for coordinated interface changes. Selective restore
takes the requested bodies, including their IDs. It does not merge edits
inside a body, reset VM state or undo I/O. Refresh affected probes.
A generation can expire under the existing history limits.

## Verification

Run `hive.editor` and `hive.live-buffer` in the matching framework checkout.
Check opposite size changes in reverse authoring order, a malformed split
between adjacent declarations, one analysis per module, and a failure
in a second file. The live test restores a different function in each
module, checks the still-running counter, freezes the mixed result and
exercises no-op, rejected and expired revisions. Check that the CLI
copies only the requested declarations and leaves both inputs unchanged
when no output option is given.
