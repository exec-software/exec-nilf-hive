# Trace one live location across calls and frames

**Status** Accepted December 28, 2026, as part of NIL-0250.

## Problem

First-hit sweeps can miss a changed argument later in a loop. Replaying
the entire entry to collect each observation advances a cooperative
animation and can put the debugger on the wrong tick.

## Decision

Keep one hit by default. Let a session request up to 128 previews per
run. Pass the bound through the private SDK channel and require a
matching receipt for larger requests. Retain the first hit in `vm.probe`
and expose the ordered events through `vm.probes`. Check sequence,
location and total visits at the completed boundary.

Add `capture_trace` and `nilprofile --regress` options for one graph
operation or one source line. Run 1–120 consecutive frames from an
accepted boundary, with no inventory pass. Apply any checkpoint once
before the first measured frame. Carry typed state between frames and
save the graph slice once. Compare observations in frame and hit order.
Include the first changed variable or input ID without exposing values
in the default diagnostic. Keep existing sweep references unchanged.

## Tradeoffs

One site per trace keeps observations on the same timeline. Each
preview has a cost. A difference after the retained prefix may be
invisible if totals, selected state and output still agree. One source
line may correspond to several instructions. The VM counts visits to
the first one it reaches in that run. Detailed records are private.

## Verification

Run `hive.live-rerun`, `hive.probe-regression` and `hive.probe-trace`.
Follow the [loop example](../../README.md#follow-a-loop-across-frames).
Confirm a frame 2, hit 3 difference, a matching restored generation
and six omitted hits. Check an intermittent site with zero visits in
the first and last frames and require an unconfirmed larger limit to fail.
