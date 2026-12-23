from email.parser import BytesParser
from email import policy
import io
import os
import sqlite3
import unittest
from unittest.mock import patch
import test_drafts
import test_protocol
from agent_mail import operations
from agent_mail.settings import home


class AppendWire(test_protocol.Wire):
    pending = None
    received = None

    def send(self, data):
        if self.pending:
            tag, length = self.pending
            if self.received is None:
                if len(data) != length:
                    raise AssertionError
                self.received = data
                return
            if data != b"\r\n":
                raise AssertionError
            self.pending = None
            reply = {
                "ok": b"OK [APPENDUID 321 9]",
                "plain": b"OK",
                "no": b"NO",
                "bad": b"BAD",
            }.get(self.mode)
            self.stream = io.BytesIO(
                b"* OK notification\r\n"
                + (tag + b" " + reply + b" sensitive\r\n" if reply else b"")
            )
            return
        tag, cmd = data.rstrip().split(b" ", 1)
        if cmd == b'LIST "" "Drafts"':
            payload = b'* LIST (\\Drafts) "/" "Drafts"\r\n'
        elif cmd == b'EXAMINE "Drafts"':
            payload = b"* 0 EXISTS\r\n* OK [UIDVALIDITY 321] v\r\n"
        elif cmd.startswith(b"UID SEARCH UNDELETED SINCE ") and cmd.endswith(
            b' HEADER Message-ID "<stub@example.org>"'
        ):
            payload = b"* SEARCH 7\r\n"
        elif cmd.startswith(b'APPEND "Drafts" (\\Draft) {') and cmd.endswith(b"}"):
            self.calls.append(b"APPEND")
            if self.mode == "early":
                self.stream = io.BytesIO(tag + b" NO sensitive\r\n")
            else:
                self.pending = (tag, int(cmd.split(b"{")[1][:-1]))
                self.stream = io.BytesIO(b"+ continue\r\n")
            return
        else:
            return super().send(data)
        self.calls.append(cmd.split()[0])
        self.stream = io.BytesIO(payload + tag + b" OK done\r\n")


class CreateTest(unittest.TestCase):
    setUp = test_drafts.DraftTest.setUp
    use_profile = test_drafts.DraftTest.use_profile
    call = test_drafts.DraftTest.call
    enabled = test_drafts.DraftTest.enabled
    draft = test_drafts.DraftTest.draft
    sample = test_drafts.DraftTest.sample
    message = staticmethod(test_drafts.DraftTest.message)
    command = test_drafts.DraftTest.command

    def confirmed(self, data):
        return data | {"confirmation": self.draft("preview", data)["confirmation"]}

    def create(self, data, code=0):
        return self.draft("create", data, "--confirm", expected=code)

    def test_wire_outcomes(self):
        data = self.sample()
        wires = []

        def connect(*args, **kwargs):
            wires.append(AppendWire(mode))
            return wires[-1]

        mode = "ok"
        self.imap.side_effect = connect
        data["id"] = self.call("search", "--config", "-", data={"subject": "release"})[
            "messages"
        ][0]["id"]
        for i, (mode, code) in enumerate(
            (
                ("ok", 0),
                ("plain", 0),
                ("no", 4),
                ("early", 4),
                ("bad", 5),
                ("disconnected", 5),
            )
        ):
            request = self.confirmed(data | {"key": f"{i:032x}"})
            result = self.create(request, code)
            wire = wires[-1]
            self.assertEqual(wire.calls.count(b"APPEND"), 1)
            self.assertEqual(wire.calls[-2:], [b"APPEND", b"LOGOUT"])
            self.assertTrue(
                set(wire.calls)
                <= {
                    b"CAPABILITY",
                    b"LOGIN",
                    b"EXAMINE",
                    b"UID",
                    b"LIST",
                    b"APPEND",
                    b"LOGOUT",
                }
            )
            if code == 0:
                self.assertEqual(
                    result, {"state": "saved", "key": request["key"], "saved": True}
                )
            if mode == "early":
                self.assertIsNone(wire.received)
            else:
                msg = BytesParser(policy=policy.default).parsebytes(wire.received)
                self.assertEqual(msg["In-Reply-To"], "<stub@example.org>")
                self.assertEqual(msg["To"], data["to"])
                self.assertEqual(
                    msg.get_content().splitlines(), data["body"].splitlines()
                )
            os.chdir(self.other)
            self.create(request, code)
            self.assertIs(wires[-1], wire)
        self.smtp.assert_not_called()
        self.assertFalse((home() / "receipts.sqlite3").exists())

    def test_proof(self):
        data = self.confirmed(self.sample())
        self.draft("create", data, expected=2)
        self.draft("preview", data, "--confirm", expected=2)
        for changes in (
            {"body": "changed"},
            {"to": "other@example.org"},
            {"subject": "new"},
            {"key": "c" * 32},
        ):
            self.create(data | changes, 2)
        self.draft_validity += 1
        self.create(data, 2)
        self.draft_validity -= 1
        self.enabled("Other")
        self.create(data, 2)
        self.enabled()
        self.session.list.return_value = ("NO", [b"sensitive"])
        self.create(data, 4)
        self.session.append.assert_not_called()
        self.assertFalse((home() / "drafts.sqlite3").exists())

    def test_disk(self):
        data = self.confirmed(self.sample())
        with patch.object(operations, "reserve", side_effect=sqlite3.DatabaseError):
            self.create(data, 1)
        self.session.append.assert_not_called()
        self.session.append.return_value = ("OK", [b"sensitive"])
        with patch.object(operations, "finish", side_effect=sqlite3.DatabaseError):
            self.create(data, 5)
        self.create(data, 5)
        self.create(data | {"subject": "changed"}, 2)
        self.session.append.assert_called_once()

    def test_interrupt(self):
        data = self.confirmed(self.sample())
        self.session.append.side_effect = KeyboardInterrupt
        self.create(data, 5)
        self.create(data, 5)
        self.session.append.assert_called_once()
