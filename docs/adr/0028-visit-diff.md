# Compare every visit and retain only changed previews

**Status** Accepted December 28, 2026, as part of NIL-0252.

## Problem

A one-pixel change in Stillwater can occur at stroke 293 of 413. The
first 128 debugger samples, total count, final state and output can all
agree. Keeping every full event would repeat the same graph hundreds of
times and store private values that nobody needs to inspect.

## Decision

Make `probe_stream=True` an explicit live-session option. Verify the
interpreter's acknowledgement and the location, sequence and final
count of each run. Deliver numbered probes to a synchronous consumer
and discard them after use. A failed send ends the event channel so
a second record cannot complete a partially written line.

Use `capture_visits` for a portable reference and `compare_visits` for
a new execution. Both start from a completed boundary, apply any named
checkpoint once, and measure consecutive frames at one graph or line
location. Check all frames even after the diagnostic limit is reached.

Store SHA-256 fingerprints of canonical JSON per visible field, grouped
by name into Base64 columns of 32-byte entries. Reserve the digest of
empty bytes for an absent field. A visible null hashes as JSON null.
Fingerprint stdout as raw bytes and the selected typed state and graph
slice as canonical JSON. Keep exit codes, visit and instruction counts.
Ignore instruction totals when deciding equality.

Report one difference per changed ordinal with every changed field
name. Count unmatched tail visits individually. Report changes in
graph, output, exit status and selected state separately. Keep at most
128 diagnostics. Only an explicit details request includes current
values of changed fields. Keep the sampled trace format unchanged.

## Tradeoffs

The reference grows with visits and visible fields. Fingerprints can
cost more space than small raw numbers. They support equality checks
and cannot supply a previous preview. They are deterministic, so small
values may be guessed. Treat files as private. Matching by position
can produce many changes after an insertion. Streamed execution spends
time on the debugger and may block behind the reader. Missing coverage,
a partial event or a limit violation prevents a successful comparison.
An inspector can only compare the previews exposed by the VM.

## Verification

Run `hive.live-wire`, `hive.live-rerun`, `hive.probe-trace` and
`hive.visit-diff`. Follow [the SDK example](../../README.md#compare-every-visit).
Verify that a changed graph argument at visit 199 survives a comparison
of 600 calls, that restoration matches, and that the line checker counts
all 14 differences even with retention disabled. Exercise empty frames,
typed values, added and missing visits, malformed references, a stalled
reader and an older host that cannot confirm streaming.
