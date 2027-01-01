# Reopen the evidence linking graph visits to output bytes

**Status** Accepted January 1, 2027.

## Problem

A live comparison identifies a changed input, but its process and
temporary output disappear. Repeating a run can change timing or the
sequence of events. A visit number alone cannot identify a write.
Some calls emit nothing, others emit several records and later records
can cover earlier pixels.

## Decision

Make retaining evidence explicit. `compare_visits(..., retain=True)`
feeds the same observed events to the comparison and a second recorder.
The result's `reference` contains the actual current fingerprint columns,
generation and caller information. Caller tables and completed arithmetic
are local to each revision. The default comparison keeps only its bounded
differences. A retained reference requires at least one visit.

`VisitIndex` validates and decodes a reference once. It uses one-based
frames and hits. It can test a candidate mapping, identify a site with
its callers nearest first, or match a known set of integer cursor values.
A missing input and a visible null differ. An integer differs from a
floating-point number or Boolean. Unknown cursors stay unknown.

A host builds a `Provenance` capture with named asset views and visit
references, each accompanied by the exact source snapshot supplied by
the host. Direct edges assign a disjoint byte range to one observed
visit. Match the explicitly supplied values against the reference.
Optionally check the following hit in the same frame, for example to
bound a cursor advance. Derived edges map a final interval to the whole
contributing interval of a different asset. An edge from a displayed
run to a 16-byte drawing record can cover any number of pixels. The
host determines visibility and resolves overwrites before recording.
A capture must have an acyclic dependency graph.

`trace` and `explain` follow paths from the requested bytes to their
inputs. Split at every boundary. Return complete, partial or unknown
coverage, with a null writer for each gap. `outputs` traverses assets
in dependency order. It reports direct intervals and recorded derived
effects with a contributing input that intersects them. A valid visit
with no recorded output is unknown. No query reconstructs unseen writes.

## Storage and limits

Use an ordinary HVA1 archive. Its logical contents start with HVP1 and
a little-endian u32 byte count, followed by a canonical ASCII JSON index
using sorted keys and compact separators. The index declares named
streams, assets and sorted edges. For each stream, append source bytes
and canonical visit JSON. Then append each original HVA1 asset in name
order. Lengths derive all boundaries. There are no filesystem references,
code execution or extraction on open. The normal archive publisher checks
each distinct asset payload before atomically creating a new file.

Require a trusted outer root. Recheck source digests, inner archive
indexes, every observation and all range mappings on open. Consult
only the needed asset segments on lookup. Use `verify` to read all
payloads. Explicit source or asset export requires a new destination.

Limit a capture to 64 assets, 16 streams, 65,536 edges, 16 asset levels,
an 8 MiB index and 64 MiB combined source and visit data. A single source
is at most 8 MiB. Each observation has at most 128 named scalars and
4 KiB of JSON. A query can follow at most 64 MiB of logical ranges and
return at most 4,096 paths or effects. Reject overflow without silently
dropping paths.

## Tradeoffs

Self-contained captures duplicate some data, but remain usable after a
temporary build is gone. Reopening validates the evidence up front.
Sparse ranges keep unknown ownership explicit. This preserves declared
observations and host-supplied dependencies, including the host's
assertion of which source was active. A root identifies bytes. Trust
in the recorder and the approval channel is still required.

Captures can contain proprietary source, asset bytes, selected raw
observations and fingerprints. Opt in only when they can be protected.
Never publish a capture automatically. Opening one does not run its code.

## Verification

Run the framework tests `hive.provenance`, `hive.visit-diff` and
`hive.visit-chains`. Move the capture, delete the original fixtures,
then inspect it using only the sealed SDK ZIP. Check both directions,
unknown and partial coverage, wrong pins, corruption, overlap, cycles,
duplicate destinations and byte-exact source recovery. Compare a retained
nested reference with an independent run of a deterministic fixture.
