# Resolve semantic coordinates against pinned binary graphs

**Status** Accepted January 1, 2027.

## Problem

Asking a debugger for file offset 8,978,054 discards the intent of a
pixel query. A sample, pixel or record field can span two pages or two
independently pinned graphs. Reading just the first byte can miss a
change. A per-byte scan can also repeatedly expand a megabyte of data
to answer a two-byte question.

## Decision

Keep the HVA1 archive and HVD1 leaves unchanged. Resolve zero-based
coordinates in a host `AssetView`. The resulting `Selection` binds the
selector, representation and logical offset to that revision. Its JSON
receipt shows the typed value, exact bytes in storage order and all
physical fragments. Each fragment names a segment, leaf digest, page,
payload and physical archive offset.

Support three explicit layouts.

- Interleaved integer PCM in a RIFF WAVE file. Accept format 1, 8-bit
  unsigned or 16/24/32-bit signed little-endian values. A frame has
  one sample per channel. Walk aligned chunks to locate the data.
- One fixed-rate, uncompressed BGR24 DIB stream in classic RIFF AVI.
  Require consistent headers, direct full-sized frames, matching indices
  when present and at most 65,536 frames. Normalize row direction and
  remove stride padding when extracting an HVD1 raster.
- Packed integer and color records. An explicit host schema names each
  field, width and byte order. Require complete records after a bounded
  prefix. There is no expression evaluator or file-controlled schema.

The view caches the two most recently verified segments, reads only
the requested slices and indexes the media layout once. Keep the source
stable while the archive is open. A write creates a separate snapshot
using fixed-width replacement. A new view resolves the next revision.
An unchanged selector, layout and byte offset are required for replay.

A locked live probe calls `hive_data_bytes` once per touched segment.
Check every fragment length before revealing any data. Return one
complete hex value or a refusal. Compare the guest result against the
host bytes before reporting a typed value. Run the original, the new
revision with stale leaf pins, the new revision with approved pins and
the original again in one VM. Trust in both archive roots belongs to the
host. The guest authenticates the supplied leaves against their pins.

Stream an iterable of uniformly sized BGR24 image graphs through a
classic AVI encoder and into HVA1. Reserve the exact output length,
check frame count, shape, rate and RIFF bounds, and publish exclusively
after the generator completes. No temporary AVI is needed.

## Tradeoffs

The ABI covers the selected bytes. Decoding a format and choosing the
correct field remain host responsibilities. Quick inspection checks
the index and touched segments. Full-file verification is separate.
A cached immutable leaf reflects the approved bytes already read.
Reopen the archive to observe external changes. A replacement still
writes a complete new archive.

The AVI index may require touching many segments. This path deliberately
excludes compressed codecs, multi-stream AVI, OpenDML, RF64 and
floating-point WAV. Opaque storage remains available for these files.
Record names describe a layout supplied by the caller. The same bytes
may have multiple interpretations.

## Verification

Run `hive.wav-view`, `hive.avi-view`, `hive.asset-views` and
`hive.data-ranges`. Exercise integer limits, odd padding, both row
directions, a shared page, and a two-segment word where only one leaf
changes. The stale read must reveal no partial value. Check every
Stillwater frame against the native raster and an independent AVI
decoder. Repeat the demo from an extracted SDK.

The [AVI container reference](https://learn.microsoft.com/en-us/windows/win32/directshow/avi-riff-file-reference)
and [bitmap layout](https://learn.microsoft.com/en-us/windows/win32/api/wingdi/ns-wingdi-bitmapinfoheader)
describe the headers used here. The [WAVE format reference](https://learn.microsoft.com/en-us/windows/win32/api/mmreg/ns-mmreg-waveformatex)
describes PCM channel and sample layout.
