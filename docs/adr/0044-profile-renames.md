# Compare moved graph sites and account for unchanged call targets

**Status** Accepted December 31, 2026.

## Problem

An author saved a graph under another name to keep the original for
comparison. Every executed node appeared as a removal and an addition.
Two functions in different files can share a name and node IDs, so
dropping the file from every identity would pair unrelated work.

The target view had a separate ambiguity. When all call counts matched,
it returned an empty list even for a program with many named calls.

## Decision

Use an optional old-to-new mapping for node and function comparisons.
Accept up to 128 explicit, one-to-one moves between names recorded in
only one side's graph sites. Check the full indexes before applying any
filter. Rewrite the keys of the earlier index in memory, retain the new
names in the result and echo the mapping once. Leave both captures and
the default file-sensitive comparison intact. Reuse this rule for
standalone captures and live frames.

Count equal positive target buckets in `unchanged` before applying the
row limit. Keep the changed-only default. With `--include-unchanged`,
append equal buckets ordered by descending call count and then name.
The target grouping already ignores file paths. Use the static query
from [the graph call decision](0043-graph-call-sites.md) for unexecuted callers.

## Tradeoffs

The operator asserts that the move preserves identity. The tool cannot
verify this across arbitrary edits. Regenerated graphs may need grouping
by function instead. Unexecuted graphs have no measured identities to
pair. A target spelling can combine several implementations. Names
and mappings belong to private views and cannot appear in summaries.

## Verification

Run `hive.profile-comparison`, `hive.profile`, `hive.live-profile` and
`hive.profile-summary` in the assembled framework. Compare a renamed
Stillwater entry and a second copy with a one-literal change. The first
comparison should have no changes after pairing. The second should
preserve differences in other modules and work outside graph functions.
Check matching and offsetting call counts separately.
