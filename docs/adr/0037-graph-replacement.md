# Replace one graph in a live source snapshot

**Status** Accepted December 29, 2026, with NIL-0273 through NIL-0275.

## Problem

A compiled NIL author can emit a new private function with a different
number of graph records. Editing a literal cannot express this change.
Searching a binary module for the old bytes can hit a copy embedded in
a text payload. Rewriting the whole module can discard unrelated edits.

## Decision

Index the assembler's top-level function and graph spans together.
`Source.graph_declaration(name)` returns one bare graph declaration.
`source.replace_graph(name, declaration)` accepts the bytes of a single
complete function or a graph builder and returns a checked new source.
Leave any outer annotations in place. Reindex the whole candidate in its
module context, compare the signature and trailing metadata byte for byte
and ask the compiler to check the result. A missing or ambiguous target,
tree body, extra declaration or changed interface fails before publication.

Use `hive_inline` to generate the replacement in NIL. Composed kernels
keep the output self-contained. The [three authors](../../samples/authoring/README.md)
now pass a single factor to a helper which uses it twice. The shared
binding survives expansion and one literal edit still changes both uses.

## Tradeoffs

A whole graph can change its node IDs. Refresh probes and origin maps
when the topology changes. Literal editing is still preferable for single
values. Reindexing and checking cost more than replacing raw bytes.
The compiler sees all surrounding imports and module state, and rejected
changes leave the original snapshot and working file intact. Saving,
pushing to a live buffer and freezing a revision are separate operations.

## Verification

In the matching Framework checkout, run
`ctest --test-dir .execute/djinn-void/cmake -R '^(hive.editor|hive.authoring|nil.kernels)$' --output-on-failure`.
The editor test uses a decorated function that reads global state and
embeds its original bytes elsewhere in the module. It executes the new
body, restores the original and checks structural and semantic refusals.
The relay client still reads 12 and 42 across the three authoring routes.
