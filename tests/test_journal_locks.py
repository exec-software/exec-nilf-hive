"""Exercise journal writer ownership with real SQLite connections and subprocesses."""

from contextlib import closing
import fcntl
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

# Load this checkout alongside its matching nilcompiler opcode definitions.
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hive", ROOT / "__init__.py")
hive = importlib.util.module_from_spec(spec)
sys.modules["hive"] = hive
spec.loader.exec_module(hive)
from hive import journal

FILES = {"main.ny": b"edition one"}


def darwin():
    # Select the Darwin policy without changing the host seen by SQLite.
    return patch.object(journal, "sys", types.SimpleNamespace(platform="darwin"), create=True)


def new_writer(path):
    return journal._Writer.create(path, "main.ny", FILES, 4, 4096)


def child(path, action):
    with darwin():
        reader = journal.LiveJournal(path)
        assert reader.files() == FILES
        try:
            writer = journal._Writer.reopen(reader, None)
        except RuntimeError as exc:
            if action == "busy" and "another live buffer owns" in str(exc):
                return
            raise
        assert action == "interrupt"
        writer.record({"main.ny": b"edition two"})
        os._exit(73)  # The kernel must release ownership on an abrupt editor exit.


class Ownership(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="hive ownership ")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name).resolve() / "app.sqlite"
        self.lock = self.path.with_name("app.sqlite.hive-lock")

    def check_child(self, action, expected):
        result = subprocess.run([sys.executable, "-I", "-S", "-B", __file__, str(self.path), action],
                                timeout=15)
        self.assertEqual(result.returncode, expected)

    def test_darwin_locks_only_the_sibling_and_recovers_after_crash(self):
        with darwin():
            with closing(new_writer(self.path)) as writer:
                self.assertFalse(os.path.samestat(os.fstat(writer.fd), self.path.stat()))
                self.assertTrue(os.path.samestat(os.fstat(writer.fd), self.lock.stat()))
                self.assertEqual(self.lock.stat().st_mode & 0o077, 0)
                self.assertEqual(self.path.stat().st_mode & 0o077, 0)
                self.assertEqual(writer.record(FILES), 1)
                before = journal.LiveJournal(self.path)
                with self.assertRaisesRegex(RuntimeError, "another live buffer owns"):
                    journal._Writer.reopen(before, None)
                self.check_child("busy", 0)
                inode = self.lock.stat()
            self.check_child("interrupt", 73)
            self.assertTrue(os.path.samestat(inode, self.lock.stat()))
            self.assertEqual(self.lock.read_bytes(), b"")
            with self.assertRaisesRegex(RuntimeError, "stale journal view"):
                journal._Writer.reopen(before, None)
            current = journal.LiveJournal(self.path)
            self.assertEqual(current.files()["main.ny"], b"edition two")
            with closing(journal._Writer.reopen(current, None)) as owner:
                self.assertEqual(owner.record(FILES), 3)

    def test_darwin_refuses_replaced_lock_and_reader_needs_no_lock(self):
        with darwin():
            with closing(new_writer(self.path)) as writer:
                writer.record(FILES)
                self.lock.unlink()
                self.lock.touch(mode=0o600)
                with self.assertRaisesRegex(RuntimeError, "replaced"):
                    writer.record({"main.ny": b"rejected"})
            self.lock.unlink()
            reader = journal.LiveJournal(self.path)
            self.assertEqual(reader.files(), FILES)
            self.assertFalse(self.lock.exists())
            with closing(journal._Writer.reopen(reader, None)):
                self.assertTrue(self.lock.exists())

    def test_darwin_rejects_unusable_companions_without_modifying_them(self):
        other = self.path.with_name("other")
        other.touch(mode=0o600)
        with darwin():
            for kind in ("symlink", "hard link", "nonempty", "public", "fifo"):
                with self.subTest(kind=kind):
                    if kind == "symlink":
                        self.lock.symlink_to(other)
                    elif kind == "hard link":
                        os.link(other, self.lock)
                    elif kind == "fifo":
                        os.mkfifo(self.lock, 0o600)
                    else:
                        self.lock.touch(mode=0o600)
                        if kind == "nonempty":
                            self.lock.write_bytes(b"keep")
                        else:
                            self.lock.chmod(0o644)
                    with self.assertRaises((OSError, ValueError)):
                        new_writer(self.path)
                    self.assertFalse(self.path.exists())
                    if kind == "nonempty":
                        self.assertEqual(self.lock.read_bytes(), b"keep")
                    self.lock.unlink()

    @unittest.skipUnless(sys.platform.startswith("linux"), "older SDKs lock the Linux database")
    def test_linux_excludes_the_original_database_lock_in_both_directions(self):
        with closing(new_writer(self.path)) as writer:
            writer.record(FILES)
            with self.path.open("rb+") as old:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(old, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.path.open("rb+") as old:
            fcntl.flock(old, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, "another live buffer owns"):
                journal._Writer.reopen(journal.LiveJournal(self.path), None)
        self.assertFalse(self.lock.exists())


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[2] in ("busy", "interrupt"):
        child(Path(sys.argv[1]), sys.argv[2])
    else:
        unittest.main()
