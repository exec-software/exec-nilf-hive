# Reconcile both sides of a live profile

**Status** Accepted December 28, 2026, as part of NIL-0246.

## Problem

Stillwater needed to separate the cost of its three language entries from
shared terrain code. A comparison exposed the latest ranking and a list of
changes. An unchanged file disappeared from that list. A mean multiplied
by a frame count can lose precision. Work below the ranking limit was
hard to distinguish from work without a source.

## Decision

Use the same summary for each selected window. Record `total` for the
selected additive metric, `hotspots`, `groups`, `truncated` and `remainder`
using integers for every count. The sum of displayed group totals,
`remainder` and `unattributed` equals `total`. Provide the same accounting
for frames that exceeded a requested budget. Keep the existing paired
changes, rankings and endpoint rules.

## Tradeoffs

The previous window requires a second bounded ranking and adds rows to
the reply. The history retains no additional sites. Each side selects
its own largest groups, so a missing row in a truncated view can still
have a nonzero cost. Use the existing changes list for deltas.

## Verification

Run `hive.frame-window` and `hive.live-profile`. Check totals above the
exact integer range of a double, zero missed frames, a one-row limit,
unlabelled work, measured allocations, two generations and a retained
endpoint. Use Stillwater to reconcile unchanged file costs on both
sides of a live edit.
