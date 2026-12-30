# Derive the relay graph from one body in each frontend

**Status** Accepted December 29, 2026, with NIL-0271 and NIL-0272.

## Problem

The [relay example](../../samples/authoring/README.md) used two copies
of a calculation. Its scalar code used two constants while the editable
graph shared a single literal. A change to one copy could leave a
plausible but incorrect demonstration.

## Decision

Each author declares a scalar function with a kernel annotation and
calls the generated builder. Ny and Matrix bind the literal to a local.
The Hivemind author creates the literal explicitly with `current()(2)`
and reuses its handle. The builder writes graph v1 with existing opcodes.
The annotation travels as ordinary declaration metadata. No new Python
execution hook or wire revision is needed.

The author finds the unique literal by value, then the shared Ny helper
takes two snapshots around a single edit. The first returns 12 at input
5 and the second returns 42. The scalar function stays unchanged.

## Tradeoffs

A generated kernel only covers straight-line signed integer computations
with immutable locals, arithmetic, comparisons and strict selection.
The compiler rejects guarded division and remainder because evaluating
both arms can introduce a fault. Use the host graph builder for effects
or lazy control flow. A shared local gives one editable ID. For multiple
equal literals, keep explicit handles or use the source editor by ID.
Structural rewrites may renumber operations.

## Verification

Regenerate `author.hvb` in a temporary directory as described in the
sample. Run `ctest --test-dir .execute/djinn-void/cmake -R '^(hive.authoring|nil.kernels)$' --output-on-failure`
from a matching Framework checkout. The tests compare exact bytes across
frontends and execute the snapshots on both VM routes and LLVM when enabled.
