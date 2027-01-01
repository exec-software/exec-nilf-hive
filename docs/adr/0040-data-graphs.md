# Keep data in typed graphs of shared byte spans

**Status** Accepted December 31, 2026.

## Problem

A live frame changes in place. A pixel coordinate is useful to a viewer,
a byte offset is useful to a debugger, and a digest identifies a specific
recording. Repeating a row at 3× scale used to require storing it three
times. A node per byte would make even a small picture expensive to edit.

## Decision

Use the separate, inert HVD1 format for a single typed asset. The ordered
edges of the root are logical spans. Each span points at a physical
payload. The span ID is its zero-based position and survives a same-layout
edit. Physical indices and offsets may change. Bind an observation to
the wire SHA-256, span and within-span offset. For a live run, also
record the code generation and run. A file cannot supply executable
nodes, callbacks, links to files or codec names.

All integers are little-endian unsigned 32-bit. The 20-byte header is
the four ASCII bytes `HVD1`, kind, width, height and logical byte count.
The count may not exceed 8 MiB.

| Kind | Dimensions | Logical span |
| --- | --- | --- |
| 1, bytes | Both zero | 4096 bytes, last page may be short |
| 2, UTF-8 | Both zero | Same pages, validate the entire sequence including boundaries |
| 3, BGR24 | Each 1 through 16384 | One tightly packed row, top first, blue then green then red |

For a raster require exactly width × height × 3 logical bytes. For other
kinds, zero length means zero spans. Immediately after the header, store
one index per span. Starting with zero physical payloads, each index
either refers to an earlier payload or introduces the next consecutive
index. Only the last page can be short and it must introduce a new index.
Store each introduced payload in index order immediately after the table.
Reject gaps, extra bytes and incomplete tables or payloads. No recursion or
offset arithmetic controlled by arbitrary pointers is needed.

The SDK writer interns equal bytes in first-use order. Readers also accept
distinct payloads with equal contents. For example, a two-pixel-wide
image with rows A, B, A stores the indices 0, 1, 0 and twelve payload
bytes. Replacing span 2 does not change span 0. Diffs compare logical
contents, even when every subsequent physical index has moved.

## Tradeoffs

This design favors random queries and bounded edits. At 1× a picture
without repeated rows pays four extra bytes per row plus the header.
An edit builds a complete new immutable snapshot. Inserting bytes can
shift later page IDs. UTF-8 pages can split characters. PNG export
encodes RGB pixels and drops source-container metadata. A byte graph
can preserve any bounded file verbatim, including compressed audio.
Restoring those bytes does not validate or transcode their contents.

A trusted host can supply an expected SHA-256 over the complete file.
Compare it before interpreting the graph and consume the same immutable
bytes. A checksum from the file's own publisher needs an independent
trust decision. For a deployed application, a host could verify a signed
manifest binding the executable, assets and version before launching it.
The host would also need to enforce rollback and update policy. HVD1
supplies no signing authority, scanner, isolation or execution permission.
Development replay deliberately accepts different pins from its operator.

## Verification

Run the matching framework's `hive.data-graph` test. Check the sealed
CLI outside the checkout, truncated tables, freshly pinned malformed
layouts, Unicode across a page, raw round trips, independent PNG decoding,
a shared row edit and a fixed-width guest read in three languages. Replay
two images with their trusted pins in one VM. Verify acceptance, refusal
of the second image under the first pin, acceptance of the approved
second pin and restoration of the first image in one generation.
