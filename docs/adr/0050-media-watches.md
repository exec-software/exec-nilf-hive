# Follow logical text and media values across archive revisions

**Status** Accepted January 1, 2027.

## Problem

Changing one Unicode scalar can move a later value without changing it.
A YUV component can represent several displayed pixels. A visit to a
drawing routine might produce zero, one or several records. Byte offsets,
screen coordinates and visit numbers alone cannot identify the write.

## Decision

Retain the HVA1 index, HVD1 leaves and guest range reader. A host view
resolves zero-based logical coordinates against one stable open archive.

- Text defaults to UTF-8. Skip an initial UTF-8 BOM or follow a UTF-16LE
  or UTF-16BE BOM. Preserve that signature, CR, LF, CRLF, embedded NULs
  and the exact scalar sequence. A column counts Unicode scalars. A
  selection or replacement spans 1–1024 scalars on one line. A leading
  U+FEFF cannot be inserted at byte zero because it would become a BOM.
- Index complete scalars in roughly 1 MiB blocks. Never split a CRLF
  pair. Discover checkpoints on demand and retain two decoded blocks.
  Inspection validates the blocks read. Before a text edit, validate the
  entire source. A size-changing splice streams a new canonical archive
  and verifies even fully removed leaves. Fixed-size edits keep the
  existing segment replacement path.
- Read signed AIFF and AIFF-C v1 NONE at 8/16/24/32 bits, plus AIFF-C
  sowt at 16 bits. Require one interleaved stream and a positive integral
  rate. Honor the SSND offset, IFF padding and sample byte order.
- Index fixed-rate 8-bit YUV4MPEG2 with explicit mono, 420, 420jpeg,
  420mpeg2, 420paldv, 422 or 444 planes. Use native plane coordinates.
  Reject guessing the color matrix, transfer function or chroma siting.
  Limit dimensions to 16,384, frames to 65,536 and stream and frame
  header lines to 1,024 and 128 bytes. The index skips frame bodies.
- Pair an AVI or Y4M view with a WAV or AIFF family view on a shared
  zero origin. For frame i, the first sample index is the ceiling of
  i × sample_rate × fps_den / fps_num. The next boundary is exclusive.
  Compute both with integer arithmetic. Require complete audio coverage.
- A watch reports both selected values, roots, locations and two
  independent facts. Did the content change? Did its logical byte
  offset move? A watch compares completed revisions. It neither pauses
  at a CPU store nor attributes an arbitrary write to code.
- A replay binds both address plans into one NIL program. The host
  verifies the archive roots and supplies the actual and approved plan
  plus the leaf pins. Reject a mismatched plan even if shrinking a
  selection leaves a byte-identical first leaf. Check every needed leaf
  before emitting any bytes. The four runs share a process and generation.
- Use `visit_matches` to check candidate values against the fingerprints
  of a validated visit. Frame and hit are one-based as in the debugger.
  An absent value differs from null. Matching values alone do not prove
  causation. A host can additionally check the cursor on the next visit,
  the actual emitted record and the final rendered output.

## Tradeoffs

A resize can change every segment after it. Text lookup for a distant
location must decode the preceding blocks once. A grapheme can occupy
multiple scalar columns. Explicit counts let a replacement span a
different number of scalars. An arbitrary insertion earlier on the same
line can change what a coordinate denotes.

The SDK performs no implicit media decoding or external process launch
to inspect a file. Keep an original compressed movie as its own archive.
A host may supply decoded tracks as separate revisions. Their pins cover
those tracks, without claiming equivalence to a compressed bitstream or
preservation of timestamps, encoder delay or edit lists. Align tracks
before using a common clock. Existing format and guest limits still apply.

## Verification

Run the framework checks `hive.text-view`, `hive.aiff-view`,
`hive.y4m-view`, `hive.media-watch` and `hive.visit-diff`.
Check boundary splits, a changing text width, an unchanged relocated
value, stale plan rejection, precise fractional rates and exact undo.
In Stillwater, run `python3 -IB tools/check_motion.py --watch --chain`.
Compare the input on the reported visit with the changed command and
both displayed pixels, then confirm restoration.

The [AIFF-C format](https://www.mmsp.ece.mcgill.ca/Documents/AudioFormats/AIFF/Docs/AIFF-C.9.26.91.pdf),
[QuickTime sound description](https://developer.apple.com/documentation/quicktime-file-format/sound_sample_descriptions)
and [FFmpeg Y4M reader](https://ffmpeg.org/doxygen/trunk/yuv4mpegdec_8c_source.html)
give the container conventions used by the fixtures.
