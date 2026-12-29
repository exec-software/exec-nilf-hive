# Compare debugger locals and checkpoint state on source lines

**Status** Accepted December 28, 2026, as part of NIL-0249.

## Problem

The graph checker has no stops in a standalone Ny or Matrix program.
Even in a mixed project, a caller can change a local that never reaches
the graph or the output. Scratchpads can also keep their entire working
state in globals and have no locals at the selected stop.

## Decision

Expose `capture_lines` and two explicit CLI forms. Use `--lines` for
executed project lines and repeat `--line FILE:N` for selected lines.
Keep the graph check as the default. Resolve one-based lines using the
current live profile and accepted project files. The reference cannot
choose files to open. Skip VM bookkeeping and `nilstd/` profile names.

Reuse the discovery pass, site budget and consistency checks. Sample
the first hit on each line and keep debugger local previews. Capture
typed checkpoint inputs and inspect their final values after every
replay. Compare only corresponding line reports with the same selection
and state names. Include the changed local's name in `ProbeMismatch`
when available. Keep values in detailed records. If the Djinn driver
exits before the first event, point callers to the project audit and log.

## Tradeoffs

Each selected line requires a run. Checkpoint inspection adds a request
per run when state is selected. Source edits may move a line. Matching
compares observations at the chosen coordinates, without requiring
identical source bytes. Bounded debugger previews cannot establish
equality of entire arrays or opaque values. External effects repeat.

## Verification

Follow the [standalone examples](../../README.md#compare-ny-and-matrix-source-lines).
Run `hive.probe-regression` and `hive.live-session` in the framework.
The tests distinguish a changed local from a changed final global,
restore the caller in one VM and relocate a Matrix reference. A missing
line, clipped local table or incompatible selection must fail.
