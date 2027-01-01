# Find named call sites in graph source

**Status** Accepted December 31, 2026.

## Problem

A profile can show how often an operation ran. An author reviewing a
change to a helper also needs to find calls in functions and branches
that the workload missed. Searching every function listing individually
requires repeated disassembly and returns unrelated node details.

## Decision

Expose `Source.calls(function=None, *, target=None, limit=32, skip=0)`
and `python3 -m hive FILE [FUNCTION] --calls [--target NAME]`. Reuse the
indexed snapshot and match the canonical target shown by a node query.
Count only matching sites before paging in wire order. An unfiltered
count needs no target decoding.

Each `nil.calls.v1` row identifies the enclosing function and local
`call` ID, the operation, target, optional receiver ID and result
discard flag. Cover call, invoke, method, do_method and apply, including
typed and named arguments, nested regions and graph tests. Reject
ambiguous function identities. The CLI can attach an author location
from a snapshot-checked origin map.

## Tradeoffs

The query reports sites regardless of reachability. Two receiver types
can have the same member name. Follow the receiver ID to inspect its
producer, or use a runtime trace to observe dispatch. Tree calls have
no stable graph ID. The query skips them and never follows imports,
compiles a program or executes the guest. Counting filtered sites still
requires comparing every candidate target.

## Verification

Run the framework tests with
`ctest --test-dir .execute/djinn-void/cmake -R '^hive[.](calls|eager-calls|origin-queries)$' --output-on-failure`.
Check all five call forms, both arms of a choice, exact filtering before
paging, absent and stale origins, ambiguous declarations and read-only
CLI behavior. Run `python3 -m hive hive/samples/05-points.hvb --calls --target delta`
and follow the result with `python3 -m hive hive/samples/05-points.hvb main 22 --slice up`.
