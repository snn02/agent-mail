"""Offline IMAP framing using the runtime parser and synthetic streams.

For APPEND tests subclass Wire and handle a synchronizing literal in send:
respond with a continuation, count the bytes, then close the stream before
the tagged result to exercise the unknown outcome. Never log the payload."""

import imaplib
import io
import unittest
import test_contract
from unittest.mock import patch


class Wire(imaplib.IMAP4):
    def __init__(self, mode="normal"):
        self.mode = mode
        self.calls = []
        super().__init__()

    def open(self, *args, **kwargs):
        self.stream = io.BytesIO(b"* OK test only\r\n")

    def read(self, size):
        return self.stream.read(size)

    def readline(self):
        return self.stream.readline()

    def shutdown(self):
        self.stream.close()

    def send(self, data):
        tag, cmd = data.rstrip().split(b" ", 1)
        payload = b""
        self.calls.append(cmd.split()[0])
        if cmd == b"CAPABILITY":
            payload = b"* CAPABILITY IMAP4rev1\r\n"
        elif cmd.startswith(b"LOGIN "):
            pass
        elif cmd == b'EXAMINE "INBOX"':
            payload = (
                b"* 1 EXISTS\r\n* OK [UIDVALIDITY 321] v\r\n* OK [UIDNEXT 8] n\r\n"
            )
        elif cmd.startswith(b"UID SEARCH UID ") and b"UNDELETED SINCE " in cmd:
            payload = b"* SEARCH 7\r\n"
        elif cmd.startswith(b"UID FETCH 7 ") and b"BODY.PEEK[" in cmd:
            if self.mode == "refusal":
                self.stream = io.BytesIO(tag + b" NO sensitive\r\n")
                return
            if self.mode == "lost":
                self.stream = io.BytesIO(b"")
                return
            section = cmd.split(b"BODY.PEEK[")[1].split(b"]")[0]
            hdr = b"From: reader@example.org\r\nSubject: release\r\nMessage-ID: <stub@example.org>\r\n\r\n"
            full = hdr + b"Mail text\r\n"
            literal = hdr if section else full
            payload = (
                b"* 1 FETCH (FLAGS (\\Seen) RFC822.SIZE %d BODY[%s]<0> {%d}\r\n"
                % (len(full) + (self.mode == "size"), section, len(literal))
                + literal
                + b" UID 7)\r\n"
            )
            if self.mode == "first":
                payload = payload.replace(b" UID 7)", b")").replace(
                    b"(FLAGS", b"(UID 7 FLAGS"
                )
        elif cmd == b"LOGOUT":
            payload = b"* BYE test\r\n"
        else:
            raise AssertionError("Unexpected wire operation")
        self.stream = io.BytesIO(payload + tag + b" OK done\r\n")


class ProtocolTest(unittest.TestCase):
    setUp = test_contract.ContractTest.setUp
    use_profile = test_contract.ContractTest.use_profile
    call = test_contract.ContractTest.call

    def test_wire(self):
        self.use_profile(policy={"allow_history": True})

        def connect(*args, **kwargs):
            self.wire = Wire(self.mode)
            return self.wire

        self.imap.side_effect = connect
        for self.mode in ("first", "normal"):
            self.assertEqual(self.call("folders")["folders"][0]["folder"], "INBOX")
            row = self.call("search", "--config", "-", data={"subject": "REL"})[
                "messages"
            ][0]
            key = row["id"]
            self.assertTrue(row["seen"])
            self.assertEqual(
                self.call("get", "--id", key)["message"]["body"].strip(), "Mail text"
            )
            self.assertEqual(len(self.call("thread", "--id", key)["messages"]), 1)
            self.assertIn(b"EXAMINE", self.wire.calls)
        for self.mode in ("refusal", "lost", "size"):
            with patch("agent_mail.cli.emit") as emit:
                from agent_mail.cli import main

                self.assertEqual(main(["get", "--account", "test", "--id", key]), 4)
                self.assertNotIn("sensitive", str(emit.call_args_list))
                self.assertNotIn("Mail text", str(emit.call_args_list))
        self.smtp.assert_not_called()
