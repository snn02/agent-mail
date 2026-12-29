import base64
import io
import json
import sys
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch, call

import test_contract
from agent_mail import setup_folders as wizard, settings
from agent_mail.cli import main


def wire(value):
    return (
        "&"
        + base64.b64encode(value.encode("utf-16-be"))
        .decode()
        .rstrip("=")
        .replace("/", ",")
        + "-"
    )


class Console(io.StringIO):
    def isatty(self):
        return True


class SetupTests(unittest.TestCase):
    use_profile = test_contract.ContractTest.use_profile

    def setUp(self):
        test_contract.ContractTest.setUp(self)
        self.use_profile(mode="read-only", policy={"limit": 4, "since": "2026-01-02"})
        self.sent = "INBOX.Team." + wire("Отправленные")
        self.target = "INBOX.Team." + wire("Черновики")
        self.entries = {
            "INBOX": "",
            "Other": "",
            self.sent: r"\Sent",
            self.target: r"\Drafts",
        }
        self.session.list.side_effect = self.listing
        self.session.select.side_effect = None
        self.session.select.return_value = ("OK", [b"0"])
        self.backup = self.path.with_suffix(".folder-backup")

    def listing(self, ref, pattern):
        self.assertEqual(ref, '""')
        return "OK", [
            f'({flag}) "." "{name}"'.encode()
            for name, flag in self.entries.items()
            if pattern in ('"*"', f'"{name}"')
        ]

    def execute(self, answers, restore=False, code=0):
        out, err = Console(), Console()
        args = ["setup-folders", "--account", "test"] + (
            ["--restore"] if restore else []
        )
        with (
            patch.object(sys, "stdin", Console(answers)),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            actual = main(args)
        self.assertEqual(actual, code, err.getvalue())
        self.session.uid.assert_not_called()
        self.session.append.assert_not_called()
        self.session.fetch.assert_not_called()
        self.smtp.assert_not_called()
        self.assertFalse(list(self.path.parent.parent.glob("*.sqlite3")))
        self.assertNotIn("hidden-test-value", err.getvalue() + out.getvalue())
        self.assertNotIn("example.org", err.getvalue() + out.getvalue())
        self.messages = err.getvalue()
        if not code:
            return json.loads(out.getvalue())["status"]
        self.assertEqual(out.getvalue(), "")
        self.assertIn(f'"code": {code}', self.messages)

    def test_history_cannot_activate_dormant_writes(self):
        for mode in ("full", "drafts"):
            with self.subTest(mode=mode):
                self.use_profile(
                    mode=mode,
                    policy={"draft_folder": self.target, "allow_history": False},
                )
                old = self.path.read_bytes()
                self.execute("1\n1\n1\nДА\n", code=2)
                self.assertIn("выберите 3", self.messages)
                self.imap.assert_not_called()
                self.assertEqual(self.path.read_bytes(), old)
                self.assertFalse(self.backup.exists())

    def test_attachment_consent_and_raw_warning(self):
        self.use_profile(
            mode="read-only",
            policy={"allow_attachments": True, "allow_raw_messages": True},
        )
        old = self.path.read_bytes()
        self.assertEqual(self.execute("1\n1\n\n"), "cancelled")
        self.assertIn(settings.RAW_WARNING, self.messages)
        self.assertIn("разрешить также скачивание", self.messages)
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(self.execute("1\n1\n1\n1\nДА\n"), "saved")
        self.assertTrue(settings.can_attach(settings.account("test")))
        self.assertEqual(self.execute("ДА\n", True), "restored")
        self.assertEqual(self.path.read_bytes(), old)

    def test_roundtrip(self):
        old = self.path.read_bytes()
        self.assertEqual(self.execute("3\n1\n1\nДА\n"), "saved")
        self.assertIn("INBOX.Team.Черновики", self.messages)
        self.assertNotIn("Other", self.messages)
        self.assertNotIn(self.sent, self.messages)
        self.assertEqual(
            self.session.select.call_args_list,
            [call(f'"{n}"', readonly=True) for n in ("INBOX", self.sent, self.target)],
        )
        obj = settings.account("test")
        self.assertTrue(settings.can_draft(obj))
        self.assertFalse(settings.can_send(obj) or settings.can_raw(obj))
        self.assertEqual(obj["policy"]["allowed_read_folders"], ["INBOX", self.sent])
        self.assertEqual(obj["policy"]["draft_folder"], self.target)
        self.assertEqual(obj["policy"]["limit"], 4)
        self.assertEqual(str(obj["policy"]["since"]), "2026-01-02")
        self.assertEqual(self.execute("3\n1\n1\n"), "unchanged")
        self.imap.reset_mock()
        self.assertEqual(self.execute("ДА\n", True), "restored")
        self.imap.assert_not_called()
        self.assertEqual(self.path.read_bytes(), old)

    def test_preserve_full_and_limit_drafts_only(self):
        self.use_profile(
            mode="full",
            policy={"allow_raw_messages": True, "allowed_read_folders": ["Other"]},
        )
        self.assertEqual(self.execute("2\n1\n1\nДА\n"), "saved")
        obj = settings.account("test")
        self.assertTrue(
            settings.can_send(obj) and settings.can_raw(obj) and settings.can_draft(obj)
        )
        self.assertEqual(obj["policy"]["allowed_read_folders"], ["Other"])

    def test_cancel_and_tty(self):
        old = self.path.read_bytes()
        with (
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
            patch.object(sys, "stdin", io.StringIO("3\n1\n1\nДА\n")),
        ):
            self.assertEqual(main(["setup-folders", "--account", "test"]), 2)
        self.execute("3\n\n")
        self.password.assert_not_called()
        self.imap.assert_not_called()
        self.execute("3\n1\n0\n")
        self.session.select.assert_not_called()
        self.assertEqual(self.execute("3\n1\n1\nнет\n"), "cancelled")
        self.assertEqual(self.path.read_bytes(), old)
        self.assertFalse(self.backup.exists())

    def test_unconfirmed_roles(self):
        for flag in ("", r"\NoSelect \Drafts", r"\Trash \Drafts", r"\Sent \Drafts"):
            self.entries[self.target] = flag
            self.execute(
                "3\n1\n1\nДА\n", code=4 if "Trash" in flag or "Sent" in flag else 2
            )
        self.session.select.assert_not_called()
        self.assertFalse(self.backup.exists())

    def test_multiple_and_stale(self):
        self.use_profile(
            mode="drafts",
            policy={
                "allow_history": True,
                "allowed_read_folders": ["INBOX", "Old"],
                "draft_folder": "Wrong",
            },
        )
        self.entries["Prefix/Sent Mail"] = r"\Sent"
        self.entries["Drafts"] = r"\Drafts"
        self.execute("3\n1\n2\n0\n")
        self.assertFalse(self.backup.exists())
        self.execute("3\n1\n2\n1\n1\n1\nДА\n")
        p = settings.account("test")["policy"]
        self.assertEqual(p["allowed_read_folders"], ["INBOX", "Prefix/Sent Mail"])
        self.assertEqual(p["draft_folder"], self.target)

    def test_protocol(self):
        for rows in (
            [None],
            [b'() "/" INBOX', b'() "/" inbox'],
            [b'() "/" "bad\n"'],
            [b'(\\Sent) NIL "X*"'],
            [b'(\\Drafts) "/" "&zz-"'],
            [b'() "/" INBOX'] * 2049,
        ):
            with self.assertRaises(settings.Problem):
                wizard.catalog(rows)
        self.assertEqual(
            wizard.catalog([b"() NIL inbox", b'(\\Sent) "/" Sent']),
            {"INBOX": 0, "Sent": 1},
        )

    def test_role_changes(self):
        def changed(ref, pattern):
            if pattern == f'"{self.sent}"':
                self.entries[self.sent] = ""
            return self.listing(ref, pattern)

        self.session.list.side_effect = changed
        self.execute("3\n1\n1\nДА\n", code=2)
        self.assertFalse(self.backup.exists())

    def test_readonly_failure(self):
        self.session.select.return_value = ("NO", [b"private"])
        self.execute("3\n1\n1\nДА\n", code=4)
        self.assertNotIn("private", self.messages)
        self.assertFalse(self.backup.exists())

    def test_legacy_and_invalid(self):
        self.use_profile()
        self.execute("", code=2)
        self.use_profile(mode="full", imap=None)
        self.execute("", code=2)
        self.imap.assert_not_called()

    def test_changed_profile(self):
        self.execute("3\n1\n1\nДА\n")
        self.use_profile(mode="read-only")
        before = self.path.read_bytes()
        self.execute("ДА\n", True, code=2)
        self.assertEqual(before, self.path.read_bytes())

    def test_no_overwrite(self):
        old = self.path.read_bytes()
        with patch("agent_mail.setup_folders.os.replace", side_effect=PermissionError):
            self.execute("3\n1\n1\nДА\n", code=1)
        self.assertEqual(self.path.read_bytes(), old)
        with self.assertRaises(settings.Problem):
            wizard.write_change(self.path, b"stale", b"new", False)
        self.assertEqual(old, self.path.read_bytes())
