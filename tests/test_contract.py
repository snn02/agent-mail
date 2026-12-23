"""Public CLI contract, including the report loader's deferred MIME flow."""

import base64
import io
import json
import os
import smtplib
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_mail.cli import main
from agent_mail.settings import Problem
from test_client import DRAFT, PROFILE, Mailbox


class ContractTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": str(base)}))
        stack.callback(os.chdir, Path.cwd())
        os.chdir(base)
        accounts = base / "agent-mail" / "accounts"
        accounts.mkdir(parents=True)
        self.path = accounts / "test.json"
        self.path.write_text(json.dumps(PROFILE), encoding="utf-8")
        self.other = base / "проект 2"
        self.other.mkdir()
        self.mail = Mailbox()
        self.password = stack.enter_context(
            patch(
                "agent_mail.inbox.password_from_windows",
                return_value="hidden-test-value",
            )
        )
        self.send_password = stack.enter_context(
            patch(
                "agent_mail.delivery.password_from_windows",
                return_value="hidden-test-value",
            )
        )
        imap = stack.enter_context(patch("agent_mail.inbox.imaplib.IMAP4_SSL"))
        self.imap = imap
        self.session = imap.return_value.__enter__.return_value
        self.session.login.return_value = ("OK", [b"ok"])
        self.session.select.side_effect = self.mail.select
        self.session.response.side_effect = self.mail.response
        self.session.uid.side_effect = self.mail.uid
        self.smtp = stack.enter_context(patch("agent_mail.delivery.smtplib.SMTP_SSL"))
        stack.enter_context(
            patch("socket.create_connection", side_effect=AssertionError)
        )

    def call(self, cmd, *args, data=None, expected=0):
        argv = [cmd]
        if cmd != "ack":
            argv += ["--account", "test"]
        argv.extend(args)
        stream = io.TextIOWrapper(
            io.BytesIO(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        )
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "stdin", stream),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = main(argv)
        self.assertEqual(expected, code, err.getvalue())
        self.assertNotIn("hidden-test-value", out.getvalue() + err.getvalue())
        if code:
            error = json.loads(err.getvalue())
            self.assertIsInstance(error, dict)
            self.assertIsInstance(error["error"], str)
            self.assertTrue(error["error"].strip())
            if code != 6:
                self.assertEqual(error["code"], code)
                self.assertEqual(out.getvalue(), "")
                return
        else:
            self.assertEqual(err.getvalue(), "")
        return json.loads(out.getvalue())

    def test_deferred_consumer(self):
        self.assertEqual(self.call("check"), {"connected": True})
        query = {"filters": [{"id": "daily", "subject": "ОТЧЁТ"}], "select": "daily"}
        args = ["--config", "-"]
        preview = self.call("preview", *args, data=query)
        self.assertEqual(preview["checked"], 1)
        self.assertEqual(preview["messages"][0]["filter"], "daily")
        self.assertNotIn("receipt", preview["messages"][0])
        self.assertEqual(self.mail.body_calls, 0)
        batch = self.call("read", *args, "--raw", "--defer-ack", data=query)
        self.assertEqual(batch["account"], PROFILE["account"])
        self.assertEqual(batch["validity"], "100")
        self.assertFalse(batch["more"])
        row = batch["messages"][0]
        self.assertEqual(row["uid"], "7")
        self.assertEqual(
            base64.b64decode(row["eml_base64"], validate=True), self.mail.raw
        )
        self.assertEqual(row["from"], "robot@example.org")
        self.assertEqual(row["subject"], "Новый отчёт")
        self.assertEqual(row["filter"], "daily")
        for field in ("body", "attachments", "content_type"):
            self.assertNotIn(field, row)
        repeat = self.call("read", *args, "--raw", "--defer-ack", data=query)
        self.assertEqual(repeat, batch)
        for _ in range(2):
            ack = self.call("ack", "--input", "-", data={"receipts": [row["receipt"]]})
            self.assertEqual(ack, {"acknowledged": 1})
        self.assertEqual(self.call("read")["messages"], [])
        again = self.call("read", *args, "--raw", "--defer-ack", data=query)
        self.assertEqual(again["messages"], [])
        self.mail.validity = b"101"
        normal = self.call("read")["messages"][0]
        self.assertEqual(normal["body"].strip(), "Проверка")
        self.assertEqual(normal["content_type"], "text/plain")
        self.assertEqual(self.call("read")["messages"], [])
        os.chdir(self.other)
        self.assertEqual(self.call("read")["messages"][0]["attachments"], ["a.csv"])

    def test_seen_and_partial_result(self):
        self.mail.flags = b"\\Seen"
        self.assertEqual(self.call("read")["messages"], [])
        self.assertEqual(self.mail.body_calls, 0)
        self.mail.flags = b""

        def respond(cmd, *args):
            if cmd == "search":
                return "OK", [b"7 8"]
            if args[0] == b"8":
                return "NO", [b"hidden-test-value"]
            return self.mail.uid(cmd, *args)

        self.session.uid.side_effect = respond
        batch = self.call("read", expected=6)
        self.assertEqual([x["uid"] for x in batch["messages"]], ["7"])
        self.assertEqual([x["uid"] for x in batch["errors"]], ["8"])
        self.assertEqual(self.call("preview", expected=6)["messages"], [])

    def test_safe_send(self):
        args = ["send", "--draft", "-"]
        result = self.call(*args, data=DRAFT)
        self.assertEqual(result, {"sent": False, "from": PROFILE["account"], **DRAFT})
        for invalid in ({"subject": "one\r\nBcc: other"}, {"to": "a@b.org,x@y.org"}):
            self.call(*args, "--confirm", data={**DRAFT, **invalid}, expected=2)
        self.send_password.assert_not_called()
        self.smtp.assert_not_called()
        client = self.smtp.return_value.__enter__.return_value
        client.send_message.side_effect = smtplib.SMTPServerDisconnected(
            "hidden-test-value"
        )
        self.call(*args, "--confirm", data=DRAFT, expected=5)
        client.send_message.assert_called_once()
        client.send_message.side_effect = None
        client.send_message.return_value = {}
        accepted = self.call(*args, "--confirm", data=DRAFT)
        self.assertTrue(accepted["sent"])
        self.assertEqual(accepted["to"], DRAFT["to"])
        self.assertIn("message_id", accepted)

    def test_errors(self):
        self.call("check", "--unknown", expected=2)
        self.call("ack", "--input", "-", data={"receipts": ["bad"]}, expected=2)
        self.password.side_effect = Problem("Запись недоступна", 3)
        self.call("check", expected=3)
        self.password.side_effect = OSError("hidden-test-value")
        self.call("check", expected=4)
        self.password.side_effect = RuntimeError("hidden-test-value")
        self.call("check", expected=1)
        self.password.side_effect = KeyboardInterrupt
        self.call("check", expected=130)

    def use_profile(self, **changes):
        profile = {**PROFILE, **changes}
        for key in list(profile):
            if profile[key] is None:
                del profile[key]
        self.path.write_text(json.dumps(profile), encoding="utf-8")

    def test_local_draft_and_confirm_gate(self):
        for changes in (
            {"smtp": None},
            {"mode": "read-only"},
            {"mode": "full", "smtp": None},
            {
                "credential_target": None,
                "credential_targets": {"imap": "in", "smtp": "out"},
            },
        ):
            with self.subTest(changes=changes):
                self.use_profile(**changes)
                self.assertEqual(
                    self.call("send", "--draft", "-", data=DRAFT),
                    {"sent": False, "from": PROFILE["account"], **DRAFT},
                )
                self.call("send", "--draft", "-", "--confirm", data=DRAFT, expected=2)
        self.send_password.assert_not_called()
        self.smtp.assert_not_called()
        self.imap.assert_not_called()
        self.password.assert_not_called()

    def test_denied_send_does_not_open_draft(self):
        for changes in ({"mode": "read-only"}, {"smtp": None}):
            self.use_profile(**changes)
            with patch("agent_mail.cli.read_json") as reader:
                self.call("send", "--draft", "external.json", "--confirm", expected=2)
                reader.assert_not_called()
        self.send_password.assert_not_called()
        self.smtp.assert_not_called()

    def test_invalid_profile_never_grants_send(self):
        for changes in (
            {"mode": "FULL"},
            {"mode": False},
            {"mode": "unknown"},
            {"credential_targets": {"imap": "in", "smtp": "out"}},
            {"credential_target": None, "credential_targets": {"smtp": "out"}},
            {
                "credential_target": None,
                "credential_targets": {"imap": "in", "smtp": ""},
            },
            {"mode": "full", "smtp": {"port": True, "server": "mail.example.org"}},
        ):
            self.use_profile(**changes)
            self.call("send", "--draft", "-", "--confirm", data=DRAFT, expected=2)
        self.smtp.assert_not_called()
        self.send_password.assert_not_called()

    def test_split_targets_no_fallback(self):
        self.use_profile(
            mode="full",
            credential_target=None,
            credential_targets={"imap": "in", "smtp": "out"},
        )
        self.call("check")
        self.password.assert_called_once_with("in", PROFILE["account"])
        client = self.smtp.return_value.__enter__.return_value
        self.send_password.side_effect = Problem("Нет записи.", 3)
        self.call("send", "--draft", "-", "--confirm", data=DRAFT, expected=3)
        self.send_password.assert_called_once_with("out", PROFILE["account"])
        client.login.assert_not_called()
        client.send_message.assert_not_called()
        self.send_password.side_effect = None
        client.send_message.return_value = {}
        self.assertTrue(
            self.call("send", "--draft", "-", "--confirm", data=DRAFT)["sent"]
        )
        client.send_message.assert_called_once()

    def test_modern_profile_starts_restricted(self):
        self.use_profile(mode="full")
        self.call("read", "--raw", expected=2)
        self.call("preview", "--config", "-", data={"folder": "Other"}, expected=2)
        self.password.assert_not_called()
        self.imap.assert_not_called()

    def test_windows_missing_record_and_mismatched_user(self):
        import ctypes
        from agent_mail.credentials import Credential, password_from_windows

        record = Credential()
        record.UserName = "other@example.org"

        def mismatch(target, kind, flags, dest):
            ctypes.cast(dest, ctypes.POINTER(ctypes.POINTER(Credential)))[0] = (
                ctypes.pointer(record)
            )
            return True

        with patch("agent_mail.credentials.ctypes.WinDLL", create=True) as win:
            lib = win.return_value
            lib.CredReadW.return_value = False
            with self.assertRaises(Problem) as missing:
                password_from_windows("fake", "agent@example.org")
            self.assertEqual(missing.exception.code, 3)
            lib.CredReadW.side_effect = mismatch
            with self.assertRaises(Problem) as wrong:
                password_from_windows("fake", "agent@example.org")
            self.assertEqual(wrong.exception.code, 3)
            lib.CredFree.assert_called_once()

    def test_denials_precede_imap_credentials_and_state(self):
        policy = {
            "allowed_read_folders": ["Team"],
            "limit": 2,
            "max_message_bytes": 5000,
            "since": "2026-01-01",
            "before": "2026-03-01",
        }
        self.use_profile(policy=policy)
        for obj in (
            {},
            {"folder": "team"},
            {"folder": "Team/sub"},
            {"folder": "Team", "limit": 3},
            {"folder": "Team", "max_message_bytes": 5001},
            {"folder": "Team", "since": "2025-12-31"},
            {"folder": "Team", "before": "2026-03-02"},
            {"folder": "Team", "before": "2026-01-01"},
            {"folder": "Team", "since": "2026-03-01"},
            {"folder": "Team", "allow_raw_messages": True},
            {"folder": "Team", "policy": {}},
        ):
            for cmd in ("read", "preview"):
                with self.subTest(cmd=cmd, data=obj):
                    self.call(cmd, "--config", "-", data=obj, expected=2)
        self.call(
            "read",
            "--config",
            "-",
            "--raw",
            "--defer-ack",
            data={"folder": "Team"},
            expected=2,
        )
        with patch("agent_mail.cli.read_json") as reader:
            self.call("read", "--raw", "--config", "external.json", expected=2)
            reader.assert_not_called()
        self.imap.assert_not_called()
        self.password.assert_not_called()
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())

    def test_owner_policy_cannot_be_ignored(self):
        for p in (
            False,
            {"allowed_read_folders": []},
            {"allowed_read_folders": ["INBOX", "Inbox"]},
            {"allowed_read_folders": ["bad\\folder"]},
            {"allowed_read_folders": [42]},
            {"allow_raw_messages": 1},
            {"allow_raw_message": True},
            {"since": "2026-02-29"},
            {"limit": True},
            {"max_message_bytes": 0},
            {"since": "2026-01-01", "before": "2026-01-01"},
        ):
            self.use_profile(policy=p)
            self.call("check", expected=2)
            self.call("send", "--draft", "-", "--confirm", data=DRAFT, expected=2)
        self.password.assert_not_called()
        self.send_password.assert_not_called()
        self.imap.assert_not_called()
        self.smtp.assert_not_called()

    def test_owner_bounds_and_deferred_mime(self):
        policy = {
            "allow_raw_messages": True,
            "since": "2026-01-01",
            "before": "2026-03-01",
            "max_message_bytes": len(self.mail.raw),
            "limit": 1,
        }
        self.use_profile(policy=policy)
        args = ["read", "--config", "-", "--raw", "--defer-ack"]
        first = self.call(*args, data={"folder": "iNbOx"})
        self.assertIn("01-Jan-2026", self.mail.args)
        self.assertIn("01-Mar-2026", self.mail.args)
        self.assertEqual(
            self.call(*args, data={"since": "2026-02-01", "limit": 1}), first
        )
        self.assertIn("01-Feb-2026", self.mail.args)
        receipt = first["messages"][0]["receipt"]
        for _ in range(2):
            self.call("ack", "--input", "-", data={"receipts": [receipt]})
        self.assertEqual(self.call(*args, data={})["messages"], [])

    def test_size_refusal_does_not_consume_message(self):
        self.use_profile(
            mode="read-only", policy={"max_message_bytes": len(self.mail.raw) - 1}
        )
        for cmd in ("preview", "read"):
            batch = self.call(cmd, expected=6)
            self.assertFalse(batch["messages"])
            self.assertEqual(batch["errors"][0]["uid"], "7")
        self.assertEqual(self.mail.body_calls, 0)
        self.use_profile(mode="read-only")
        row = self.call("read")["messages"][0]
        self.assertNotIn("eml_base64", row)
        self.assertEqual(row["attachments"], ["a.csv"])

    def test_owner_count_limit(self):
        self.use_profile(mode="full", policy={"limit": 1})

        def two(cmd, *args):
            if cmd == "search":
                return "OK", [b"7 8"]
            return self.mail.uid(cmd, *args)

        self.session.uid.side_effect = two
        batch = self.call("read")
        self.assertTrue(batch["more"])
        self.assertEqual([x["uid"] for x in batch["messages"]], ["7"])

    def test_doctor_is_offline_and_minimal(self):
        for profile, mode, read, raw, send in (
            ({}, "full", True, True, True),
            ({"smtp": None}, "read-only", True, True, False),
            ({"imap": None}, "full", False, False, True),
            ({"mode": "read-only"}, "read-only", True, False, False),
            ({"mode": "full", "smtp": None}, "full", True, False, False),
            ({"policy": {"allow_raw_messages": True}}, "read-only", True, True, False),
            (
                {"mode": "full", "policy": {"allowed_read_folders": ["Team"]}},
                "full",
                True,
                False,
                True,
            ),
        ):
            with self.subTest(profile=profile):
                self.use_profile(**profile)
                self.assertEqual(
                    self.call("doctor"),
                    {
                        "mode": mode,
                        "read": read,
                        "raw": raw,
                        "draft_local": True,
                        "send": send,
                        "server_checked": False,
                    },
                )
        self.path.unlink()
        self.call("doctor", expected=2)
        self.use_profile(mode="hidden-test-value")
        self.call("doctor", expected=2)
        self.use_profile(policy={"allow_raw_messages": 1})
        self.call("doctor", expected=2)
        self.imap.assert_not_called()
        self.smtp.assert_not_called()
        self.password.assert_not_called()
        self.send_password.assert_not_called()
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())

    def test_doctor_matches_execution(self):
        for mode, allow in (("read-only", False), ("full", True)):
            self.use_profile(mode=mode, policy={"allow_raw_messages": allow})
            info = self.call("doctor")
            self.smtp.return_value.__enter__.return_value.send_message.return_value = {}
            self.call(
                "send",
                "--draft",
                "-",
                "--confirm",
                data=DRAFT,
                expected=0 if info["send"] else 2,
            )
            self.call("read", "--raw", expected=0 if info["raw"] else 2)
        self.smtp.assert_called_once()
        self.imap.assert_called_once()

    def test_allowed_folder_beyond_inbox_and_no_ack_after_denial(self):
        self.use_profile(mode="read-only", policy={"allowed_read_folders": ["Team"]})

        def select(folder, readonly):
            self.assertEqual(folder, '"Team"')
            self.assertTrue(readonly)
            return "OK", [b"1"]

        self.session.select.side_effect = select
        args = ["read", "--config", "-", "--defer-ack"]
        self.call(*args, data={"folder": "INBOX"}, expected=2)
        self.call(*args, "--raw", data={"folder": "Team"}, expected=2)
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())
        self.imap.assert_not_called()
        self.password.assert_not_called()
        msg = self.call(*args, data={"folder": "Team"})["messages"][0]
        self.assertEqual(msg["attachments"], ["a.csv"])
        self.assertEqual(self.call(*args, data={"folder": "Team"})["messages"], [msg])
        self.call("ack", "--input", "-", data={"receipts": [msg["receipt"]]})
        self.assertFalse(self.call(*args, data={"folder": "Team"})["messages"])

    def test_malformed_profile_is_rejected_by_all_account_commands(self):
        for bad in (
            '{"mode":"read-only","mode":"full"}',
            '{"policy":null}',
            '{"policy":{"allow_raw_messages":true,"allow_raw_messages":false}}',
            '{"mode":"full","unknown":true}',
        ):
            text = json.dumps(PROFILE)[:-1] + "," + bad[1:]
            self.path.write_text(text, encoding="utf-8")
            for cmd in ("doctor", "check", "preview", "read"):
                self.call(cmd, expected=2)
            self.call("send", "--draft", "-", data=DRAFT, expected=2)
            self.call("send", "--draft", "-", "--confirm", data=DRAFT, expected=2)
        self.password.assert_not_called()
        self.send_password.assert_not_called()
        self.smtp.assert_not_called()
        self.imap.assert_not_called()
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())

    def test_explicit_history_access(self):
        for changes, enabled in (
            ({}, False),
            ({"mode": "full"}, False),
            ({"policy": {}}, False),
            ({"policy": {"allow_history": True}}, True),
            ({"imap": None, "policy": {"allow_history": True}}, False),
        ):
            self.use_profile(**changes)
            self.assertEqual(
                self.call("doctor", "--history"),
                {**self.call("doctor"), "history": enabled},
            )
        for invalid in (1, "yes", [], None):
            self.use_profile(policy={"allow_history": invalid})
            self.call("doctor", "--history", expected=2)
        self.use_profile(
            policy={"allow_history": True, "allowed_read_folders": list("ABCDEFGHI")}
        )
        self.call("doctor", expected=2)
        self.password.assert_not_called()
        self.imap.assert_not_called()
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())
