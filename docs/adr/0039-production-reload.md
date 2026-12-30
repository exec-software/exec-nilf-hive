# Build a production revision once per successful live edit

**Status** Accepted December 30, 2026.

## Problem

Stillwater was checking every reachable page twice before showing a
frame. The watcher needed the first compiler invocation to discover
dependencies and the second to produce an executable image. The two
invocations could read different files.

## Decision

Expose `production=True` on `LiveSession` and `LiveBuffer`, and
`--production` on `python3 -m hive.live`. Carry the session option
through the private SDK environment consumed before guest launch.
Confirm the choice on the ready event, including when launched by Djinn.

For each successful build, request `nil.dependencies.v1` from the same
compiler invocation that emits debug binary NIL. Require a complete,
bounded report with unique absolute paths, valid digests and the entry.
Verify disk contents and file identities, then bind probes to the
accepted revision. A changed input invalidates the attempt. Use the
existing analysis path after compiler failure for structured diagnostics
and missing-import watches. Analysis alone can never publish an image.

## Tradeoffs

Production builds prune test bodies before type checking. Keep the
existing analysis-first behavior by default. A rejected build may
still run both compiler commands. Graph editing can check individual
candidate modules separately. The runtime protocol, reruns, snapshots
and compatible global state remain unchanged. Use a matched SDK.

## Verification

Run the matching framework's `hive.live-session` CTest. Compare actual
compiler calls in both modes, shift a graph probe, change a dependency
after compilation, and inspect the diagnostic for an invalid Ny edit.
Run the archived client through a buffered edit with an unfinished test.
Check that the VM stays alive and its generation advances once.
