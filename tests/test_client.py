import io
import json
import sqlite3
import ssl
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import EmailMessage
from unittest.mock import patch

from agent_mail.cli import main
from agent_mail.credentials import tls_context
from agent_mail.delivery import send
from agent_mail.inbox import scan, remember, receive
from agent_mail.settings import Problem, address, query, account, pairs

PROFILE = {
    "account": "user@example.org",
    "credential_target": "test",
    "imap": {"server": "imap.example.org", "port": 993},
    "smtp": {"server": "smtp.example.org", "port": 465},
}
DRAFT = {"to": "a@example.org", "subject": "Тема", "body": "Текст"}


class Mailbox:
    validity = b"100"
    flags = b""

    def __init__(self):
        msg = EmailMessage()
        msg["From"] = "Example <robot@example.org>"
        msg["Subject"] = "Новый отчёт"
        msg.set_content("Проверка")
        msg.add_attachment(
            b"abc", maintype="application", subtype="octet-stream", filename="a.csv"
        )
        self.raw = msg.as_bytes()
        self.body_calls = 0

    def select(self, folder, readonly):
        assert readonly and folder == '"INBOX"'
        return "OK", [b"1"]

    def response(self, name):
        assert name == "UIDVALIDITY"
        return name, [self.validity]

    def uid(self, command, *args):
        if command == "search":
            assert "UNSEEN" in args and "UNDELETED" in args
            self.args = args
            return "OK", [b"7"]
        assert command == "fetch" and "BODY.PEEK" in args[1]
        data = self.raw
        if "HEADER" in args[1]:
            data = self.raw.split(b"\n\n")[0]
        else:
            self.body_calls += 1
        meta = b"1 (UID 7 FLAGS (" + self.flags + b") RFC822.SIZE %d" % len(self.raw)
        return "OK", [(meta, data), b")"]


class InboxTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE received(token TEXT PRIMARY KEY)")
        self.client = Mailbox()

    def read(self, config=None, **kw):
        return scan(self.client, PROFILE, query(config or {}), self.db, **kw)

    def test_preview_read_ack_change_validity(self):
        self.assertEqual(len(self.read(preview=True)["messages"]), 1)
        self.assertEqual(self.client.body_calls, 0)
        row = self.read()["messages"][0]
        self.assertEqual(row["body"].strip(), "Проверка")
        self.assertEqual(row["attachments"], ["a.csv"])
        remember(self.db, [row["receipt"]])
        self.assertEqual(self.read()["checked"], 0)
        self.client.validity = b"101"
        self.assertIn("eml_base64", self.read(raw=True)["messages"][0])

    def test_optional_filters(self):
        for config in (
            {"subject": "ОТЧ"},
            {"from": "robot@example.org"},
            {"since": "2026-03-01", "before": "2026-04-01"},
        ):
            self.assertEqual(len(self.read(config)["messages"]), 1)
        self.assertIn("01-Mar-2026", self.client.args)
        self.assertIn("01-Apr-2026", self.client.args)
        for config in ({"subject": "other"}, {"from": "bot@example.org"}):
            self.assertFalse(self.read(config)["messages"])

    def test_seen_race_and_size(self):
        self.client.flags = b"\\Seen"
        self.assertFalse(self.read()["messages"])
        self.client.flags = b""
        self.assertTrue(self.read({"max_message_bytes": 1})["errors"])
        self.assertEqual(self.client.body_calls, 0)

    def test_conflict_before_profile_selection(self):
        self.assertTrue(
            self.read({"filters": [{"id": "a"}, {"id": "b"}], "select": "b"})["errors"]
        )
        self.assertEqual(self.client.body_calls, 0)

    @patch("agent_mail.inbox.password_from_windows", return_value="sample")
    @patch("agent_mail.inbox.imaplib.IMAP4_SSL")
    def test_tls(self, factory, password):
        factory.return_value.__enter__.return_value.login.return_value = ("OK", [b"ok"])
        self.assertTrue(receive(PROFILE, None, None)["connected"])
        ctx = factory.call_args.kwargs["ssl_context"]
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)


class SafetyTest(unittest.TestCase):
    @patch.dict("os.environ", {"SSLKEYLOGFILE": "invalid:/keylog"})
    def test_tls_ignores_key_logging(self):
        self.assertIsNone(tls_context().keylog_filename)

    def test_validation(self):
        for obj in (
            {"from": "x\r\n@a.org"},
            {"since": "2026-02-31"},
            {"limit": False},
            {"since": "2026-09-10", "before": "2026-09-01"},
            {"password": "value"},
            {"folder": 'A"\r\nLOGOUT'},
            {"server": "other.example.org"},
            {"subjet": "typo"},
        ):
            with self.assertRaises(Problem):
                query(obj)
        with self.assertRaises(Problem):
            pairs([("a", 1), ("a", 2)])
        with self.assertRaises(Problem):
            account("../other", "imap")

    def test_addresses(self):
        for value in (
            "a@example.org,b@example.org",
            "x@example.org\r\nBcc: h@x.org",
            "A <b@x.org>",
        ):
            with self.assertRaises(Problem):
                address(value)

    @patch("agent_mail.delivery.password_from_windows")
    @patch("agent_mail.delivery.smtplib.SMTP_SSL")
    def test_dry_run_no_credentials(self, factory, password):
        self.assertFalse(send(PROFILE, DRAFT, False)["sent"])
        with self.assertRaises(Problem):
            send(PROFILE, dict(DRAFT, subject="x\nBcc: y"), True)
        factory.assert_not_called()
        password.assert_not_called()

    @patch("agent_mail.delivery.password_from_windows", return_value="sample")
    @patch("agent_mail.delivery.smtplib.SMTP_SSL")
    def test_one_recipient_and_uncertain_send(self, factory, password):
        client = factory.return_value.__enter__.return_value
        client.send_message.return_value = {}
        self.assertTrue(send(PROFILE, DRAFT, True)["sent"])
        self.assertEqual(
            client.send_message.call_args.kwargs["to_addrs"], [DRAFT["to"]]
        )
        self.assertTrue(factory.call_args.kwargs["context"].check_hostname)
        client.send_message.side_effect = TimeoutError("private")
        with self.assertRaises(Problem) as e:
            send(PROFILE, DRAFT, True)
        self.assertEqual(e.exception.code, 5)
        self.assertEqual(client.send_message.call_count, 2)

    @patch("agent_mail.cli.account", side_effect=OSError("private"))
    def test_no_error_echo(self, profile):
        for args in (["check", "--account", "work"], ["send", "--password", "private"]):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertNotEqual(main(args), 0)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("error", json.loads(err.getvalue()))
            self.assertNotIn("private", err.getvalue())
