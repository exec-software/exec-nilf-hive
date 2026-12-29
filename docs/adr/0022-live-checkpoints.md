# Replay selected globals in a live session

**Status** Accepted December 28, 2026, as part of NIL-0244.

## Problem

Stillwater advances its position on every run, including the first run
after a hot reload. Comparing consecutive frames confounds the code
change with movement. Saving source bytes alone cannot recover inputs.

## Decision

At a completed boundary, `checkpoint(*names)` reads named mutable globals
once. Keep immutable scalar values in a read-only mapping. Check the
encoded write budget immediately because inspected text can fill 64 KiB
before accounting for names or framing. Associate the result with a
private session identity, independent of operating system PID reuse.

`replay(mark)` calls the existing atomic update and rerun path, including
its generation and run checks. Accepted reloads preserve existing slot
names, types and mutability. Replay requires no compiler invocation or
second inspection. Explicit arguments and probe changes can accompany
the write. Return the ordinary completed frame.

## Tradeoffs

The caller owns the lifetime of each checkpoint. Values can be sensitive.
Keep them out of the representation, revision history and source journal.
Capture only supported scalars. Other globals, local variables, resources
and external effects continue. For comparable results the caller must
select every evolving input that matters and account for the reload run.

## Verification

Run `hive.live-checkpoint` in NIL Framework. Cover multiple scalar types,
raw bytes, exact floating-point values, invalid inputs, cross-session
reuse, atomic rejection, reruns without a compiler, a hot edit and
suspended locals. Run the README example from the packaged SDK. Verify
the three Stillwater scratchpads sample matching positions after an edit.
