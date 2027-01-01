# Limit a live stream to reviewed integer literals

**Status** Accepted December 31, 2026.

## Problem

A host previewing a sequence of palette or timing changes may want another
process to propose values for a few specific nodes. A well-typed replacement
can still change the calls, effects, imports or other files in the project.
The host needs to reject such a batch before any project file changes.

## Decision

Give `LiveBuffer` an optional `integer_limits` mapping from
`(project_path, function, node_id)` to inclusive `(minimum, maximum)`
signed i64 values. The host supplies the trusted initial project and policy.
Validate each target against the original assembler index before launching
the VM. Require one existing integer literal and an in-range starting value.
Omitting the policy keeps ordinary editing. An empty mapping locks all files.

Pin the reviewed source for each editable file. Compare each proposal in
wire order against those fixed bytes, including every opcode and ID. At
each allowed operand, read at most ten bytes, require the canonical
encoding and check the signed value. Resume comparison at the next
original span, adjusting for length changes. This checks the exact result
of substituting the approved values without indexing the proposed program.
Reject extra bytes. Refusals identify the original site or file and reason
without echoing proposed data.

Check the entire batch before retention, staging or journal changes.
Graph replacement and restore share this path after local editor checks.
A guarded session refuses
direct `vm.apply`. A policy refusal raises `PermissionError` and leaves
the draft and running VM alone. A permitted batch still passes through
the normal compiler and VM checks.

## Tradeoffs

The pinned sources count toward the buffer byte limit even after the
first generation expires. The assembler index costs additional memory.
Each proposed file requires a full byte comparison. Reopening a journal
requires the host to trust the selected snapshot and supply the policy
again. The journal never grants editing rights.

This check covers proposals submitted through the buffer. Keep the Python
host, SDK, starting code, dependencies and working directory under trusted
control. Give a remote proposer only the submission interface. File access,
VM state updates, external effects and the behavior of allowed values need
their own controls. This API provides neither isolation nor malware detection.

## Verification

Run `ctest --test-dir .execute/djinn-void/cmake -R '^hive.live-(policy|buffer|journal)$' --output-on-failure`
in the framework checkout. The packaged client changes two variable-width
operands, checks a second module and restores history in one VM. It refuses
invalid limits before startup and rejects out-of-range values, noncanonical
encodings, other node types, changed declarations and mixed-file batches
without a new frame, draft write or journal revision.
