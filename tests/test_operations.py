import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import agent_mail
from agent_mail import operations as ops
from agent_mail.settings import home, Problem


class JournalTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, LOCALAPPDATA=temp.name)
        env.start()
        self.addCleanup(env.stop)
        home().mkdir()
        self.file = home() / "drafts.sqlite3"
        self.key = "a" * 32
        self.scope = ops.fingerprint("private@example.org")
        self.request = ops.fingerprint(["mail text", "secret password"])
        self.args = self.key, self.scope, self.request

    def test_conflicts_and_storage(self):
        self.assertIsNone(ops.lookup(*self.args))
        self.assertFalse(self.file.exists())
        item, won = ops.reserve(*self.args, 100)
        self.assertTrue(won)
        self.assertEqual(ops.lookup(*self.args), item)
        self.assertEqual(ops.reserve(*self.args, 100), (item, False))
        for args in (
            (self.key, "0" * 64, self.request),
            (self.key, self.scope, "1" * 64),
        ):
            with self.assertRaises(Problem):
                ops.reserve(*args, 100)
        ops.finish(self.key, item, "refused")
        self.assertEqual(ops.lookup(*self.args).state, "refused")
        with self.assertRaises(sqlite3.DatabaseError):
            ops.finish(self.key, item, "saved")
        for value in (self.key, "private@example.org", "mail text", "secret password"):
            self.assertNotIn(value.encode(), self.file.read_bytes())
        self.assertFalse((home() / "receipts.sqlite3").exists())

    def test_locked(self):
        with closing(sqlite3.connect(self.file)) as db, patch.object(ops, "TIMEOUT", 0):
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                ops.reserve(*self.args, 100)
            db.rollback()
        self.assertTrue(ops.reserve(*self.args, 100)[1])

    def test_projects_crash_and_restart(self):
        code = """import os,sys
sys.path.insert(0,sys.argv[1])
from agent_mail.operations import reserve
sys.stdin.read(1)
item,won=reserve(*sys.argv[2:],100)
if won:
    with open("append","ab") as log:
        log.write(b"attempt")
    os._exit(10)
assert item.state=="unknown"
"""
        args = [
            sys.executable,
            "-I",
            "-B",
            "-c",
            code,
            str(Path(agent_mail.__file__).resolve().parents[1]),
            *self.args,
        ]
        projects = [home().parent / name for name in ("one", "two")]
        for project in projects:
            project.mkdir()
        with (
            subprocess.Popen(args, cwd=projects[0], stdin=subprocess.PIPE) as first,
            subprocess.Popen(args, cwd=projects[1], stdin=subprocess.PIPE) as second,
        ):
            for process in (first, second):
                process.stdin.write(b"x")
                process.stdin.close()
            self.assertEqual(sorted([first.wait(20), second.wait(20)]), [0, 10])
        subprocess.run(args, cwd=projects[1], input=b"x", check=True, timeout=20)
        self.assertEqual(
            [p.read_bytes() for p in home().parent.glob("*/append")], [b"attempt"]
        )
        self.assertEqual(ops.lookup(*self.args).state, "unknown")
