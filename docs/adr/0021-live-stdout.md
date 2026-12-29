# Capture guest stdout at a live boundary

**Status** Accepted December 28, 2026, as part of NIL-0242.

## Problem

A scratchpad that prints three numbers required an output file, an
independent reader and careful tracking of where the last run stopped.
An undrained pipe could fill before the VM returned. Output may contain
arbitrary bytes. Source snapshots cannot reconstruct a previous run.

## Decision

Enable capture only on request with `stdout_limit`. Pass the limit
through the same isolated launcher environment as profiling. A private
SDK peer is required and the ready event confirms the selected limit.
The watcher owns a nonblocking pipe for the interpreter alone. Drain
it alongside control traffic, retaining a prefix of up to 64 KiB while
counting all bytes. Keep the normal file-watching cadence during bursts.

The VM flushes, sends `waiting` and parks. At that point sample
the unread pipe count and finish draining that many bytes. Send a hex
prefix privately and expose raw bytes, total size and truncation on the
completed event. Keep the data out of public logs, profiles and source
journals. Reset only at a completed boundary. Label an interrupted run
with `stdout_from` if the generation changed while it was running.
Continue draining through cooperative cleanup.

## Tradeoffs

Capture has a pipe and encoding cost. The normal stdout path is unchanged.
A bounded prefix can split a line or UTF-8 sequence. Background writes
are attributed by observation at a boundary. A program that exits without
parking produces no final receipt. Nonblocking pipes and `FIONREAD`
are part of the POSIX live host, with no change to the guest or VM format.

## Verification

Run `hive.live-output` in NIL Framework. Exercise the packaged watcher,
all byte values, silence, output larger than a pipe, cleanup, control
requests, rejected edits, restored sources, a live edit inside a running
loop, and an event log paired with a private socket. Confirm the same
results through Djinn and Stillwater's three scratchpads.
