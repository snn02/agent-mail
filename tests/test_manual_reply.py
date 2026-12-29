"""Exercise the manual workflow in isolation, never the owner's environment."""

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

spec = importlib.util.spec_from_file_location(
    "pilot", Path(__file__).resolve().parents[1] / "tools/manual_reply.py"
)
pilot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pilot)


class ManualTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "test.zip"
        with ZipFile(self.archive, "w"):
            pass
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.address = "agent@example.org"
        self.path = self.root / "agent-mail" / "accounts" / "work.json"
        self.path.parent.mkdir(parents=True)
        self.profile = {
            "account": self.address,
            "credential_target": "test",
            "imap": {"server": "imap.example.org", "port": 993},
        }
        self.path.write_text(json.dumps(self.profile))
        self.base = self.root / "agent-mail-pilot-v170"
        self.calls = []
        self.duplicate = False
        self.overrides = {}
        self.lost = False

    def fake(self, runtime, root, *args, data):
        config = json.loads((root / "agent-mail/accounts/pilot.json").read_bytes())
        self.assertNotIn("smtp", config)
        self.assertEqual(config["policy"]["allowed_read_folders"], ["AgentMailTest"])
        self.assertNotIn("send", args)
        action = args[1] if args[0] == "draft" else args[0]
        self.calls.append(action)
        if action == "--version":
            return
        if action == "doctor":
            return dict(
                mode="drafts",
                history=True,
                drafts=True,
                send=False,
                raw=False,
                server_checked=False,
            )
        if action == "search":
            self.assertIn("--diagnostics", args)
            self.assertEqual(
                pilot.date.fromisoformat(data["before"])
                - pilot.date.fromisoformat(data["since"]),
                pilot.timedelta(days=1),
            )
            self.source = {
                "folder": "AgentMailTest",
                "subject": data["subject"],
                "from": self.address,
            }
            return (
                dict(
                    errors=[],
                    diagnostics={
                        "missing_from": 0,
                        "invalid_from": 0,
                        "different_from": 1,
                    },
                    more=False,
                    messages=[self.source | {"id": "test"}]
                    * (2 if self.duplicate else 1),
                )
                | self.overrides
            )
        if action == "preview":
            return data | {
                "saved": False,
                "confirmation": "c" * 64,
                "source": self.source,
                "from": self.address,
                "folder": "Drafts",
            }
        if action == "create":
            self.assertTrue((root / "attempt.txt").is_file())
            self.assertEqual(data["to"], self.address)
            self.request = dict(data)
            if self.lost:
                raise TimeoutError
            return dict(saved=True, key=data["key"], state="saved")
        self.assertEqual(action, "verify")
        self.assertEqual(data, self.request)
        return dict(state="saved", link="match")

    def trial(self, *answers):
        with (
            patch.object(pilot, "invoke", side_effect=self.fake),
            patch("builtins.input", side_effect=answers),
            patch("builtins.print"),
        ):
            try:
                pilot.run(self.archive, self.digest, self.root)
            finally:
                self.assertFalse(
                    (self.base / "agent-mail/accounts/pilot.json").exists()
                )
                self.assertEqual(json.loads(self.path.read_bytes()), self.profile)

    def test_incomplete_or_ambiguous_search(self):
        for result in (
            {"more": True},
            {"errors": ["missing"]},
            {"messages": []},
            {"diagnostics": {"missing_from": 1, "invalid_from": 0}},
            {"diagnostics": {"missing_from": 0, "invalid_from": 1}},
        ):
            self.overrides = result
            with self.assertRaises(ValueError):
                self.trial("FIND", "VIEW")
            self.assertNotIn("preview", self.calls)
            self.assertNotIn("create", self.calls)

    def test_confirmations(self):
        self.trial("")
        self.assertNotIn("search", self.calls)
        self.trial("FIND", "")
        self.assertNotIn("preview", self.calls)
        self.trial("FIND", "VIEW", "")
        self.assertNotIn("create", self.calls)
        self.trial("FIND", "VIEW", "SAVE", "")
        self.assertNotIn("verify", self.calls)
        self.assertEqual(self.calls.count("create"), 1)

    def test_one_attempt(self):
        self.trial("FIND", "VIEW", "SAVE", "VERIFY")
        self.assertEqual(
            self.calls, ["--version", "doctor", "search", "preview", "create", "verify"]
        )
        with self.assertRaises(ValueError):
            self.trial("FIND", "VIEW", "SAVE", "VERIFY")
        self.assertEqual(self.calls.count("create"), 1)

    def test_lost(self):
        self.lost = True
        with self.assertRaises(TimeoutError):
            self.trial("FIND", "VIEW", "SAVE", "VERIFY")
        with self.assertRaises(ValueError):
            self.trial("FIND", "VIEW", "SAVE", "VERIFY")
        self.assertEqual(self.calls.count("create"), 1)
        self.assertNotIn("verify", self.calls)

    def test_duplicate_and_tamper(self):
        self.duplicate = True
        with self.assertRaises(ValueError):
            self.trial("FIND", "VIEW")
        self.assertNotIn("preview", self.calls)
        self.calls.clear()
        self.digest = "0" * 64
        with self.assertRaises(ValueError):
            self.trial("FIND", "VIEW")
        self.assertEqual(self.calls, [])
