import io
import json
import imaplib
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import call
import test_drafts
from agent_mail.cli import main
from agent_mail.settings import Problem, home


class CheckDrafts(unittest.TestCase):
    setUp = test_drafts.DraftTest.setUp
    use_profile = test_drafts.DraftTest.use_profile
    enabled = test_drafts.DraftTest.enabled
    call = test_drafts.DraftTest.call

    def probe(self, code=0, reason=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = main(["check", "--drafts", "--account", "test"])
        self.assertEqual(actual, code)
        self.assertEqual(out.getvalue() if code else err.getvalue(), "")
        raw = err.getvalue() if code else out.getvalue()
        for value in ("private", "example.org", "hidden-test-value", "Drafts"):
            self.assertNotIn(value, raw)
        result = json.loads(raw)
        if code:
            self.assertEqual(set(result), {"code", "error", "reason"})
            self.assertEqual(result["code"], code)
            self.assertEqual(result["reason"], reason)
            self.assertTrue(result["error"])
        else:
            self.assertEqual(
                result,
                {
                    "connected": True,
                    "draft_folder_verified": True,
                    "append_checked": False,
                },
            )
        self.smtp.assert_not_called()
        self.send_password.assert_not_called()
        self.session.uid.assert_not_called()
        self.session.append.assert_not_called()

    def prepare(self):
        self.enabled()
        self.session.list.return_value = "OK", [b'(\\Drafts) "/" "Drafts"']
        self.session.select.side_effect = None
        self.session.select.return_value = "OK", [b"0"]

    def test_denied_locally(self):
        for profile in (
            {},
            {"mode": "full"},
            {"mode": "drafts", "policy": {"allow_history": True}},
            {
                "mode": "read-only",
                "policy": {"draft_folder": "Drafts", "allow_history": True},
            },
        ):
            self.use_profile(**profile)
            self.probe(2, "forbidden")
        self.use_profile(mode="drafts", policy={"draft_folder": "*"})
        self.probe(2, "profile")
        self.imap.assert_not_called()
        self.password.assert_not_called()

    def test_command_set_and_journals(self):
        self.prepare()
        self.assertTrue(self.call("doctor", "--drafts")["drafts"])
        self.imap.assert_not_called()
        self.probe()
        self.assertEqual(
            self.session.method_calls[1:],
            [
                call.list('""', '"Drafts"'),
                call.select('"Drafts"', readonly=True),
                call.response("UIDVALIDITY"),
            ],
        )
        self.assertFalse(list(home().glob("*.sqlite3*")))
        files = [home() / "receipts.sqlite3", home() / "drafts.sqlite3"]
        for path in files:
            path.write_bytes(b"untouched")
        self.probe()
        for path in files:
            self.assertEqual(path.read_bytes(), b"untouched")
        self.assertEqual(self.call("check"), {"connected": True})

    def test_access_errors(self):
        self.prepare()
        self.password.side_effect = Problem("private", 3)
        self.probe(3, "credential")
        for err in (
            OSError("private"),
            UnicodeDecodeError("utf-16-le", b"x", 0, 1, "private"),
        ):
            self.password.side_effect = err
            self.probe(3, "credential")
        self.session.login.assert_not_called()
        self.password.side_effect = None
        self.session.login.side_effect = imaplib.IMAP4.error("private")
        self.probe(4, "login")
        self.imap.side_effect = OSError("private")
        self.probe(4, "connection")
        self.imap.side_effect = KeyboardInterrupt
        self.probe(130, "interrupted")
        self.session.list.assert_not_called()

    def test_negative_replies(self):
        self.prepare()
        self.session.list.return_value = "NO", [b"private"]
        self.probe(4, "unavailable")
        self.session.list.return_value = "OK", [None]
        self.probe(4, "unavailable")
        self.session.select.assert_not_called()
        self.prepare()
        self.session.select.return_value = "NO", [b"private"]
        self.probe(4, "unavailable")
        self.session.select.return_value = "OK", [None]
        self.probe(4, "protocol")
        self.session.select.return_value = "OK", [b"bad"]
        self.probe(4, "protocol")
        self.prepare()
        self.session.response.side_effect = None
        self.session.response.return_value = "UIDVALIDITY", [None]
        self.probe(4, "uidvalidity")
