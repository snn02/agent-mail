"""Verify the stored request without fetching either body."""

import unittest
from email.parser import BytesParser
import test_create
from agent_mail.settings import home


class VerifyTest(unittest.TestCase):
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

    def setup_reply(self, state="saved"):
        self.data = self.confirmed(self.sample())
        self.session.append.return_value = (
            ("NO" if state == "refused" else "OK"),
            [b"private"],
        )
        if state == "unknown":
            self.session.append.side_effect = OSError("private")
        self.create(self.data, {"saved": 0, "refused": 4, "unknown": 5}[state])
        reply = BytesParser().parsebytes(self.session.append.call_args.args[-1])
        self.mid = str(reply["Message-ID"])
        self.original = b"Message-ID: <parent@example.org>\r\n\r\n"
        self.header = f"In-Reply-To: <parent@example.org>\r\nMessage-ID: {self.mid}\r\n\r\n".encode()
        self.flags = b"\\Draft"
        self.matches = b"9"
        self.session.uid.side_effect = self.transport
        self.password.reset_mock()
        self.session.append.assert_called_once()
        self.imap.reset_mock()
        self.bodies.clear()

    def transport(self, cmd, *args):
        if cmd == "search":
            if self.target == '"INBOX"':
                return self.command(cmd, *args)
            self.assertEqual(
                args,
                (None, "UNDELETED", "DRAFT", "HEADER", "Message-ID", f'"{self.mid}"'),
            )
            return "OK", [self.matches]
        self.assertEqual(cmd, "fetch")
        if self.target == '"INBOX"':
            uid, flags, section, raw = "7", b"", "MESSAGE-ID", self.original
        else:
            uid, flags, section, raw = (
                "9",
                self.flags,
                "MESSAGE-ID IN-REPLY-TO",
                self.header,
            )
        self.assertEqual(
            args,
            (
                uid,
                f"(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({section})]<0.1025>)",
            ),
        )
        return "OK", [
            (
                b"1 (UID " + uid.encode() + b" FLAGS (" + flags + b") RFC822.SIZE 500",
                raw,
            ),
            b")",
        ]

    def verify(self, link="unverified", state="saved"):
        db = home() / "drafts.sqlite3"
        prior = db.read_bytes()
        self.assertEqual(
            self.draft("verify", self.data), {"state": state, "link": link}
        )
        self.assertEqual(db.read_bytes(), prior)
        self.assertFalse((home() / "receipts.sqlite3").exists())
        self.session.append.assert_not_called()
        self.smtp.assert_not_called()

    def test_exact_link_and_changes(self):
        self.setup_reply()
        self.verify("match")
        self.header = self.header.replace(b"parent@", b"Parent@")
        self.verify("mismatch")
        self.draft_validity += 1
        self.verify()
        self.draft_validity -= 1
        self.validity += 1
        self.verify()
        self.validity -= 1
        self.hits = b"7 8"
        self.verify()
        self.hits = b"7"
        self.excluded.add(7)
        self.verify()

    def test_no_false_success(self):
        self.setup_reply("unknown")
        self.verify("match", "unknown")
        header = self.header
        for self.header in (
            header * 2,
            header[:-1],
            header.replace(b"parent@", b"a..b@"),
            header.replace(self.mid.encode(), b"<other@example.org>"),
            header.replace(b"In-Reply-To", b"References"),
            header.replace(b"parent@", b"bad \r\nBcc: <private@"),
        ):
            self.verify(state="unknown")
        self.header = header
        for self.flags in (b"", b"\\Draft \\Deleted"):
            self.verify(state="unknown")
        self.flags = b"\\Draft"
        for self.matches in (b"", b"9 10"):
            self.verify(state="unknown")
        self.matches = b"9"
        self.original *= 2
        self.verify(state="unknown")

    def test_local_rejections(self):
        self.setup_reply("refused")
        self.verify(state="refused")
        self.assertEqual(
            self.draft("verify", self.data | {"key": "e" * 32}),
            {"state": "not_found", "link": "unverified"},
        )
        for changes in (
            {"body": "other"},
            {"confirmation": "0" * 64},
            {"to": "other@example.org"},
            {"extra": 1},
            {"id": "bad"},
        ):
            self.draft("verify", self.data | changes, expected=2)
        for flag in ("--confirm", "--check"):
            self.draft("verify", self.data, flag, expected=2)
        self.enabled("Other")
        self.draft("verify", self.data, expected=2)
        self.use_profile()
        self.draft("verify", self.data, expected=2)
        self.imap.assert_not_called()
        self.password.assert_not_called()

    def test_network_and_local_errors(self):
        self.setup_reply()
        self.password.side_effect = OSError("private")
        self.draft("verify", self.data, expected=3)
        self.password.side_effect = None
        self.session.select.side_effect = [("NO", [b"private"]), OSError("private")]
        for _ in range(2):
            self.draft("verify", self.data, expected=4)
        (home() / "drafts.sqlite3").write_bytes(b"broken")
        self.draft("verify", self.data, expected=1)
        self.session.append.assert_not_called()

    def test_strict_search_replies(self):
        self.setup_reply()
        for bad in (b"bad", b"0", b"4294967296", b"7 7", b"9 bad"):
            self.hits = bad
            self.draft("verify", self.data, expected=4)
            self.hits = b"7"
            self.matches = bad
            self.draft("verify", self.data, expected=4)
            self.matches = b"9"
        self.session.append.assert_not_called()

    def test_own_id_compared_exactly(self):
        from agent_mail.drafts import link_fields

        own = "<nonce@" + "long." * 27 + "org>"
        raw = f"Message-ID: {own}\r\n\r\n".encode()
        self.assertEqual(
            link_fields(raw, {b"message-id"}, own=own), {b"message-id": own}
        )
        self.assertFalse(link_fields(raw, {b"message-id"}, own=own.upper()))
        self.assertFalse(link_fields(raw, {b"message-id"}))
