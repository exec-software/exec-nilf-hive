# Bound graph probes independently of profile rankings

**Status** Accepted December 28, 2026, as part of NIL-0247.

## Problem

The live host could show more than eight upstream nodes through its CLI.
The Python SDK could select a graph operation but could not choose that
bound. A Stillwater replay therefore clipped two of 34 graph traces per
generation. Raising the default would make every agent read larger events.

## Decision

Expose `probe_limit` on `LiveSession` and through `LiveBuffer`. Accept
integers from 1 through 128 and keep the default of eight. Apply the same
bound independently to nodes and edges for the life of the session.
Honor it on first bind and when binding a new probe or revision.

The launcher clears inherited settings and supplies an override to the
private SDK host through the environment. The host consumes the setting
before starting any children, validates it and reports the active bound
in `ready`. Require confirmation of non-default limits. A previous host
without a receipt can still run the original eight-node sessions.

## Tradeoffs

Larger slices increase event size and can expose additional visible
locals. Graph truncation and VM local truncation remain separate signals.
Changing the limit requires a new session. The CLI keeps its existing
`--limit` behavior. Profile queries and VM execution are unchanged.

## Verification

Run the framework's `hive.live`, `hive.live-output` and
`hive.live-checkpoint` tests. Cover startup, detach, replay, exact bounds,
invalid values, inherited settings and full profile data. In Stillwater
compare the phase calculation at limits 8 and 32 through a Djinn project.
Verify the same VM and graph locations across a live edit.
