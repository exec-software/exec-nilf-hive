# Rank profile work by graph function

**Status** Accepted December 28, 2026, as part of NIL-0211.

## Problem

Stillwater's drawing loop accounted for many of the busiest individual
operations. A short node ranking hid its full cost. Specializing the loop
also changed the IDs of subsequent nodes, which made a comparison by node
hard to interpret. Both revisions kept the same file and function names.

## Decision

Add `hive.profile.by_function(report, before=None, sort=None, limit=10)`
and `nilprofile --by-function`. Sum the selected metric over all graph sites
in each source file and function before ranking. Report the entire capture
total and the part outside graph functions in `unattributed`. That includes
Ny, Matrix and VM work. Keep calls charged to their caller, including
dispatches that have no named graph target.

Use a separate `nil.profile-functions.v1` view. Return up to 128 nonzero
groups for one capture or changed groups for a pair. Order differences by
absolute magnitude and break ties by file and function. Validate both full
captures and reject incomplete attribution. Retained bytes at a single
snapshot can be summed. Per-site peaks can occur at different times and
cannot be added.

## Tradeoffs

Renaming a file or function appears as a removal and an addition. The
grouped view hides changes that cancel within one function. Use the
existing node ranking for that detail. Function names and paths are
private capture data. Keep using `--summary` for aggregate-only exports.

## Verification

Run the framework's `hive.profile`, `hive.profile-summary` and
`hive.live-profile` tests against the packaged tools. From a pair of full
Stillwater counts-only captures, run the following commands.

```sh
nilprofile --read before.json --by-function --limit 2
nilprofile --read after.json --compare before.json --by-function
```

On seed 37, camera 0 and scale 1, specializing 11-pixel spans changed
`main.hvb`'s `box` from 72,142,428 to 57,538,778 VM instructions. Its
14,603,650-instruction reduction accounted for the entire frame difference.
Both captures had 6,407,059 instructions outside graph functions. The
rendered TGA bytes matched. This test measures instruction counts only.
