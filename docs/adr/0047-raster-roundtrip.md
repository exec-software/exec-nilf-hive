# Recover and edit a frame through its HVD1 graph

**Status** Accepted December 31, 2026.

## Problem

Stillwater could capture a frame as HVD1 and export a PNG. A standalone
image still needed a separate preprocessing step, and changing a pixel
required reconstructing an entire BGR row by hand.

## Decision

Offer explicit PNG and TGA inputs to `hive.data pack`. Both produce the
existing BGR24 graph. For Stillwater TGA, require its exact top-left
uncompressed 24-bit layout. Rebuild all 18 header bytes on export.
For PNG accept the SDK's opaque, noninterlaced RGB8 profile, including
all five [PNG scanline filters](https://www.w3.org/TR/png-3/#Filtering)
and split IDAT chunks. Require IHDR, consecutive IDAT and IEND only.
Reject extra chunks or streams, invalid CRCs, missing data, or excess
inflated bytes. Limit encoded input to 8 MiB plus 64 KiB and validate
the decoded 8 MiB graph limit before inflation.

`with_pixel` takes a displayed RGB hex value and copies one logical row.
Rebuild the snapshot in first-use order directly from spans. Shared
siblings retain their bytes. Require a trusted input pin and new output
path for the CLI edit. The graph wire version stays unchanged.

## Tradeoffs

Pixel equivalence allows a different PNG byte stream. Preserve the whole
file as bytes if compression, metadata, alpha or palette information
must survive. This deliberately narrow decoder has no image-library
dependency. Its filter loop runs in Python. The image profile is intended
for inspectable frames, with no color-management or animation semantics.

## Verification

Run `hive.data-graph`. Check the full Stillwater TGA against its graph
export, independently encoded filtered PNGs, shared row edits, an exact
undo, stale pins and an existing destination. Compare decoded RGB samples
against an independent decoder.
