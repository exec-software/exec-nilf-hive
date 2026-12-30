# Follow a forwarded argument through observed calls

**Status** Accepted December 28, 2026, with NIL-0256 and NIL-0257.

## Problem

A wrapper can forward the same parameter at every visit. The
[direct caller](0029-visit-causes.md) then identifies the wrapper
even if only one of its many callers changed. Following static users
cannot distinguish two invocations. Replaying to collect another
probe can consume a cooperative frame.

## Decision

Add `caller_depth` to the streaming API and `--caller-depth` to
`nilprofile --regress --all-visits --explain --probe`. One retains
the direct caller protocol and v2 reference. Two through eight
require an explicit acknowledgement from both the watcher and the
VM. Resolve the direct site and then its verified ancestors against
the accepted source image. Cache each resolved location and send
its positional producers once per run, including recursive calls.
An unknown location ends the usable prefix.

Use `nil.visits.v3` only for depth above one. The private reference
includes `caller_depth`, the existing `caller_table` and a dictionary
of up to 65,535 distinct `caller_paths`. A path lists one to eight
one-based site codes from the nearest caller outwards. A repeated
code describes another activation. The existing two-byte per-visit
column now indexes paths. Zero still means no direct caller. Require
first-use ordering, full coverage of both dictionaries and the same
depth on replay. Keep the 4,096-site, 128-argument and 64 MiB limits.

For each changed parameter, compare resolved sites and slot counts
before attaching a producer. Continue only if both revisions forward
the same implicit parameter. Its one-based ID selects the next
zero-based slot, even when a wrapper permutes arguments. Stop at a
rewire, a computed producer or a Ny or Matrix source line. Record
each verified outer link in the origin's `upstream` list. A missing
or changed outer site, incompatible slot or exhausted depth leaves
the proven prefix with a stop reason and `partial` status.

## Tradeoffs

The per-visit column has constant width. New paths and sites cost
dictionary space and nested probes increase socket traffic. The
comparison observes positional forwarding and does not reconstruct
intermediate values, mutations or control flow. A call chain cannot
establish a unique cause. Keep the reference private. It includes
source identities and fingerprints of potentially guessable inputs.

## Verification

Run [the host example](../../samples/host/forward.py) with the matching
SDK. Check frame two, hit three and the outer call on line nine. Run
`hive.live-wire`, `hive.live-rerun`, `hive.visit-diff`,
`hive.visit-causes` and `hive.visit-paths`. Cover two different
outer callers, a slot permutation, recursion, relocation, a changed
literal, a rewire, an unsupported boundary, malformed references,
a shallower depth and restoration in the original VM.
