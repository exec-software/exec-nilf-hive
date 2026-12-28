# Inspect retained windows ending at an exact run

**Status** Accepted December 28, 2026, as part of NIL-0229.

## Problem

The live profiler reports the run with the largest change in a group
or metric. A fresh one-frame query always returned the latest tick.
Reproducing an earlier one required saving every receipt or replaying
the application, which can change timing, mutable state and input.

## Decision

Add the optional positive integer `end_run` to the frame query shared
by completed receipts, live sessions and offline `FrameWindow` instances.
Select up to `frames` consecutive retained samples ending at that run,
inclusive. Apply the endpoint to each participating generation before
choosing the default metric or aggregating counters. A missing endpoint
reports the generation and available range. A current-only query skips
the previous generation. Without an endpoint, preserve the latest view.

## Tradeoffs

Indexing by run is possible because history admits consecutive runs and
evicts from the front. The retained count and byte limits do not change.
An early endpoint may have less preceding context than requested. The
paired check still refuses different run sequences. This selects cost
summaries. It cannot recover raw node sites or roll the program back.

## Verification

Run `hive.frame-window` and `hive.live-profile` in the framework. Select
a peak inside a window starting at run 41, inspect its budget and
signed changes, then reuse the saved receipt after another reload.
Test eviction, missing endpoints, mixed measurement modes and truncated
receipts. Check that a live query leaves the current receipt, generation
and run unchanged.
