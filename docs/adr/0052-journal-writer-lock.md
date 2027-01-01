# Keep the Darwin writer lock separate from SQLite

**Status** Implemented January 1, 2027. Framework decision NIL-0331.

## Problem

A live editor owns a source journal across many commits. Other processes
can read accepted revisions between commits. On macOS the editor's
whole-file lock on the database conflicted with SQLite's own transaction
locks. The initial write failed at the synchronous setting, before Hive
could create its tables.

## Decision

On Darwin, take the nonblocking exclusive writer lock on an empty sibling
named by appending `.hive-lock` to the journal path.
Create it with owner-only permissions. Refuse links, nonregular files,
foreign ownership, group or public access, and existing content. Check the
opened inode against the path and check both identities before each save.
Only the holder creates the journal, still exclusively and with mode 0600.
Keep the lock file after close so every opener competes on the same inode.
The kernel releases the lock on close or exit.

Keep Linux's existing database lock for exclusion with older SDKs. Leave
readers, the journal format, SQLite transaction settings, rollback recovery,
and stale revision checks unchanged. SQLite documents the risks of
[interfering with its file locks](https://sqlite.org/howtocorrupt.html).

## Tradeoffs

A macOS writer needs permission to create a sibling in the private journal
directory. Leave that empty file in place while any editor might use the
journal. It contains no source, lock state or recovery data. Readers can
inspect an existing journal without creating it. Stop all editors before
moving a journal or changing SDK versions.

Ship the lock tests in the Djinn source package so a rebuilt component can
repeat these checks alongside its matching compiler definitions. The runtime
archive contains no test code.

## Verification

Run `python3 -B tests/test_journal_locks.py` in the initialized framework’s Hive
submodule. It exercises the Darwin policy against SQLite, including competing writers, a child
that exits without cleanup, stale views and replacement. On Linux it also
checks mutual exclusion with the original database lock. Run the matching
framework journal, policy and CLI tests on macOS to exercise Darwin's
actual filesystem semantics.
