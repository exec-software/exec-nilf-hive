# Author checked effect limits

**Status** Implemented December 31, 2026.

## Problem

The shared checker expects a symbol in an effect declaration. The public
annotation builder writes Python strings as text. A graph author had to
assemble the binary fields by hand to describe a scalar calculation with
the same restrictions as Ny and Matrix.

## Decision

Export `effects(limit)` from `hive` and `hive.hvb`. It encodes a single
unnamed symbol using the existing annotation record. Restrict the helper
to `none` and `output`. The compiler remains responsible for checking the
body, following calls and reporting whether a limit was verified.

## Tradeoffs

The helper must track the checker if more limits become available.
Generic text arguments retain their type and all existing graphs keep
their encoding. This adds no host service, permission or runtime operation.

## Verification

Run the matching framework's `hive.effects` and `hive.sdk` tests. Check
the byte-exact assembler round trip, reflection, forbidden output, the
disabled feature and an ordinary text argument. Exercise the accepted
graph in the interpreter and, with LLVM enabled, in a linked executable.
