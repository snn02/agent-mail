"""One synthetic reply, then a strictly read-only IMAP conversation."""

import io
import unittest
import json
from unittest.mock import patch
from agent_mail import cli
from email.parser import BytesParser
import test_create
import test_protocol
from agent_mail.settings import home


class VerifyWire(test_protocol.Wire):
    def __init__(self, mode, raw):
        parsed = BytesParser().parsebytes(raw)
        self.mid = parsed["Message-ID"].encode()
        self.parent = parsed["In-Reply-To"].encode()
        self.steps = []
        super().__init__(mode)

    def send(self, data):
        tag, cmd = data.rstrip().split(b" ", 1)
        if cmd == b"CAPABILITY" or cmd.startswith(b"LOGIN ") or cmd == b"LOGOUT":
            return super().send(data)
        source = b"HEADER.FIELDS (MESSAGE-ID)"
        reply = b"HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO)"
        if cmd == b'EXAMINE "INBOX"':
            self.steps.append("source")
            value = b"322" if self.mode == "changed" else b"321"
            response = b"* 1 EXISTS\r\n* OK [UIDVALIDITY " + value + b"] v\r\n"
        elif (
            cmd == b"UID SEARCH UID 7:7 UNDELETED SINCE 01-Jan-2026 BEFORE 10-Jan-2026"
        ):
            self.steps.append("allowed")
            response = b"* SEARCH 7\r\n"
        elif (
            cmd
            == b"UID FETCH 7 (UID FLAGS RFC822.SIZE BODY.PEEK[" + source + b"]<0.1025>)"
        ):
            self.steps.append("source-id")
            literal = b"Message-ID: <stub@example.org>\r\n\r\n"
            response = self.fetch(b"7", b"", source, literal)
        elif (
            cmd
            == b'UID SEARCH UNDELETED SINCE 01-Jan-2026 BEFORE 10-Jan-2026 HEADER Message-ID "<stub@example.org>"'
        ):
            self.steps.append("unique")
            response = b"* SEARCH 7\r\n"
        elif cmd == b'LIST "" "Drafts"':
            self.steps.append("role")
            response = b'* LIST (\\Drafts) "/" "Drafts"\r\n'
        elif cmd == b'EXAMINE "Drafts"':
            self.steps.append("drafts")
            response = b"* 1 EXISTS\r\n* OK [UIDVALIDITY 321] v\r\n"
        elif cmd == b'UID SEARCH UNDELETED DRAFT HEADER Message-ID "' + self.mid + b'"':
            self.steps.append("find")
            response = (
                b"* SEARCH 9 10\r\n" if self.mode == "duplicate" else b"* SEARCH 9\r\n"
            )
        elif (
            cmd
            == b"UID FETCH 9 (UID FLAGS RFC822.SIZE BODY.PEEK[" + reply + b"]<0.1025>)"
        ):
            self.steps.append("link")
            parent = b"<other@example.org>" if self.mode == "other" else self.parent
            literal = (
                b"Message-ID: " + self.mid + b"\r\nIn-Reply-To: " + parent + b"\r\n"
            )
            if self.mode == "duplicate-header":
                literal += b"In-Reply-To: " + self.parent + b"\r\n"
            if self.mode == "lost":
                self.stream = io.BytesIO(b"")
                return
            flags = b"\\Seen" if self.mode == "removed" else b"\\Draft"
            response = self.fetch(b"9", flags, reply, literal + b"\r\n")
        else:
            self.steps.append("unexpected")
            raise AssertionError("Unexpected operation")
        self.stream = io.BytesIO(response + tag + b" OK private\r\n")

    @staticmethod
    def fetch(uid, flags, section, literal):
        return (
            b"* 1 FETCH (UID %s FLAGS (%s) RFC822.SIZE 500 BODY[%s]<0> {%d}\r\n"
            % (uid, flags, section, len(literal))
            + literal
            + b")\r\n"
        )


class VerifyWireTest(unittest.TestCase):
    setUp = test_create.CreateTest.setUp
    use_profile = test_create.CreateTest.use_profile
    call = test_create.CreateTest.call
    enabled = test_create.CreateTest.enabled
    draft = test_create.CreateTest.draft
    sample = test_create.CreateTest.sample
    message = staticmethod(test_create.CreateTest.message)
    command = test_create.CreateTest.command
    create = test_create.CreateTest.create
    confirmed = test_create.CreateTest.confirmed

    def test_roundtrip(self):
        with patch.object(cli, "emit", wraps=cli.emit) as emitted:
            self.roundtrip()
        self.assertTrue(emitted.called)
        for call in emitted.call_args_list:
            output = json.dumps(call.args[0], ensure_ascii=False)
            self.assertNotIn("sensitive", output)
            self.assertNotIn("private", output)
            if "link" in call.args[0] or "error" in call.args[0]:
                self.assertNotIn("@example", output)
                self.assertNotIn("Mail text", output)

    def roundtrip(self):
        data = self.sample()
        sessions = []

        def connect(*args, **kwargs):
            wire = test_create.AppendWire(mode)
            sessions.append(wire)
            return wire

        mode = "ok"
        self.imap.side_effect = connect
        row = self.call(
            "search",
            "--config",
            "-",
            data={"since": "2026-01-01", "before": "2026-01-10", "subject": "release"},
        )["messages"][0]
        data["id"] = row["id"]
        steps = [
            "source",
            "allowed",
            "source-id",
            "unique",
            "role",
            "drafts",
            "find",
            "link",
        ]
        for n, (mode, code, state) in enumerate(
            (("ok", 0, "saved"), ("disconnected", 5, "unknown"), ("no", 4, "refused"))
        ):
            self.imap.side_effect = connect
            request = self.confirmed(data | {"key": f"{n:032x}"})
            self.create(request, code)
            raw = sessions[-1].received
            self.assertEqual(
                BytesParser().parsebytes(raw)["In-Reply-To"], "<stub@example.org>"
            )
            db = home() / "drafts.sqlite3"
            saved = db.read_bytes()
            self.imap.reset_mock()
            if state == "refused":
                self.assertEqual(
                    self.draft("verify", request),
                    {"state": state, "link": "unverified"},
                )
                self.imap.assert_not_called()
            else:
                for scenario, link, limit in (
                    ("ok", "match", 8),
                    ("other", "mismatch", 8),
                    ("changed", "unverified", 1),
                    ("duplicate", "unverified", 7),
                    ("removed", "unverified", 8),
                    ("duplicate-header", "unverified", 8),
                    ("lost", None, 8),
                ):
                    wire = VerifyWire(scenario, raw)
                    self.imap.side_effect = [wire]
                    result = self.draft("verify", request, expected=0 if link else 4)
                    if link:
                        self.assertEqual(result, {"state": state, "link": link})
                    self.assertEqual(wire.steps, steps[:limit])
                    self.assertIn(
                        wire.calls,
                        (
                            [b"CAPABILITY", b"LOGIN", b"LOGOUT"],
                            [b"CAPABILITY", b"LOGIN", b"CAPABILITY", b"LOGOUT"],
                        ),
                    )
            self.assertEqual(db.read_bytes(), saved)
            self.imap.reset_mock()
            self.create(request, code)
            self.imap.assert_not_called()
            self.assertEqual(sum(w.calls.count(b"APPEND") for w in sessions), n + 1)
        self.use_profile()
        self.password.reset_mock()
        self.draft("verify", request, expected=2)
        self.imap.assert_not_called()
        self.password.assert_not_called()
        self.smtp.assert_not_called()
        self.assertFalse((home() / "receipts.sqlite3").exists())
