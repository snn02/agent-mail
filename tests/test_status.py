import unittest
from unittest.mock import patch
from email.parser import BytesParser
import test_create
from agent_mail.settings import home


class StatusTest(unittest.TestCase):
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

    def status(self, *args, expected=0):
        return self.draft("status", {"key": self.key}, *args, expected=expected)

    def test_not_found(self):
        data = self.sample()
        self.assertEqual(self.status("--check"), {"state": "not_found"})
        self.draft("status", data, expected=2)
        self.draft("preview", data, "--check", expected=2)
        self.status("--confirm", expected=2)
        (home() / "drafts.sqlite3").write_bytes(b"broken")
        self.status(expected=1)
        self.password.assert_not_called()
        self.imap.assert_not_called()

    def test_local(self):
        data = self.sample()
        for i, (tag, state, code) in enumerate(
            (("NO", "refused", 4), ("OK", "saved", 0))
        ):
            self.key = f"{i:032x}"
            self.session.append.return_value = tag, [b"private"]
            self.create(self.confirmed(data | {"key": self.key}), code)
            self.password.reset_mock()
            self.imap.reset_mock()
            self.assertEqual(self.status(), {"state": state})
            self.password.assert_not_called()
            self.imap.assert_not_called()
            self.session.uid.side_effect = None
            self.session.uid.return_value = "OK", [b""]
            self.assertEqual(
                self.status("--check"), {"state": state, "observation": "unverified"}
            )
            self.session.uid.side_effect = self.command

    def test_check_unknown(self):
        data = self.confirmed(self.sample())
        self.session.append.side_effect = OSError("private")
        self.create(data, 5)
        mid = BytesParser().parsebytes(self.session.append.call_args.args[-1])[
            "Message-ID"
        ]
        expected = f"Message-ID: {mid}\r\n\r\n".encode()

        def verify(cmd, *args):
            self.assertEqual(self.target, '"Drafts"')
            if cmd == "search":
                self.assertEqual(
                    args,
                    (None, "UNDELETED", "DRAFT", "HEADER", "Message-ID", f'"{mid}"'),
                )
                return "OK", [hits]
            self.assertEqual(cmd, "fetch")
            self.assertEqual(
                args,
                (
                    "9",
                    "(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]<0.1025>)",
                ),
            )
            return "OK", [
                (b"1 (UID 9 FLAGS (" + flags + b") RFC822.SIZE 500", literal),
                b")",
            ]

        flags = b"\\Draft"
        self.session.uid.side_effect = verify
        for hits, literal, matched in (
            (b"9", expected, True),
            (b"9 10", expected, False),
            (b"", expected, False),
            (b"9", expected.replace(b"<", b"<x"), False),
            (b"9", expected * 2, False),
        ):
            self.assertEqual(
                self.status("--check"),
                {
                    "state": "unknown",
                    "observation": "match" if matched else "unverified",
                },
            )
        hits, literal = b"9", expected
        for flags in (b"", b"\\Seen", b"\\Draft \\Deleted"):
            self.assertEqual(self.status("--check")["observation"], "unverified")
        self.session.uid.reset_mock()
        self.draft_validity += 1
        self.assertEqual(self.status("--check")["observation"], "unverified")
        self.session.uid.assert_not_called()
        self.draft_validity -= 1
        with patch.object(self.session, "uid", side_effect=OSError("private")):
            self.status("--check", expected=4)
        self.assertEqual(self.status(), {"state": "unknown"})
        self.create(data, 5)
        self.session.append.assert_called_once()
        self.smtp.assert_not_called()
        self.password.reset_mock()
        self.enabled("Other")
        self.status("--check", expected=2)
        self.use_profile()
        self.status("--check", expected=2)
        self.password.assert_not_called()
