import test_history
from datetime import date
from agent_mail.history import reference
import base64
import unittest
import test_contract
from agent_mail import drafts
from agent_mail.settings import account, Problem


class DraftTest(unittest.TestCase):
    setUp = test_contract.ContractTest.setUp
    use_profile = test_contract.ContractTest.use_profile
    call = test_contract.ContractTest.call

    def enabled(self, folder="Drafts"):
        self.use_profile(
            mode="drafts",
            smtp=None,
            policy={"allow_history": True, "draft_folder": folder},
        )
        return account("test")

    def test_rights(self):
        for profile in (
            {},
            {"mode": "full"},
            {"mode": "drafts"},
            {"mode": "full", "policy": {"allow_history": True}},
            {
                "mode": "read-only",
                "policy": {"allow_history": True, "draft_folder": "Drafts"},
            },
        ):
            self.use_profile(**profile)
            self.assertFalse(self.call("doctor", "--drafts")["drafts"])
            with self.assertRaises(Problem):
                drafts.destination(self.session, account("test"))
        self.session.list.assert_not_called()
        for bad in ("INBOX", "*", "D%", "&", "bad\n", 1):
            self.enabled_invalid(bad)
        self.enabled()
        self.assertNotIn("drafts", self.call("doctor"))
        info = self.call("doctor", "--drafts", "--history")
        self.assertTrue(info["history"] and info["drafts"])
        self.assertFalse(info["send"])
        self.call("preview", "--config", "-", data={"folder": "Drafts"}, expected=2)
        self.call("send", "--draft", "-", "--confirm", data={}, expected=2)
        self.use_profile(
            mode="full", policy={"allow_history": True, "draft_folder": "Drafts"}
        )
        info = self.call("doctor", "--drafts")
        self.assertTrue(info["drafts"] and info["send"])
        self.imap.assert_not_called()
        self.password.assert_not_called()
        self.smtp.assert_not_called()

    def enabled_invalid(self, bad):
        self.use_profile(
            mode="drafts", policy={"allow_history": True, "draft_folder": bad}
        )
        self.call("doctor", "--drafts", expected=2)

    def test_exact_destination(self):
        name = (
            "Mail/&"
            + base64.b64encode("Черновики".encode("utf-16-be"))
            .decode()
            .rstrip("=")
            .replace("/", ",")
            + "-"
        )
        entry = b'(\\HasNoChildren \\Drafts) "/" "' + name.encode() + b'"'
        profile = self.enabled(name)
        for data in (
            [None],
            [entry, entry],
            [entry.replace(b"Drafts", b"Sent")],
            [entry + b"other"],
            [entry.replace(b"Drafts", b"Drafts \\Noselect")],
            [entry.replace(b"Mail", b"Hidden")],
        ):
            self.session.list.return_value = "OK", data
            with self.assertRaises(Problem):
                drafts.destination(self.session, profile)
        self.session.select.assert_not_called()
        self.session.list.return_value = "OK", [entry]
        self.session.select.side_effect = [("NO", [b"private"]), ("OK", [b"0"])]
        with self.assertRaises(Problem):
            drafts.destination(self.session, profile)
        self.assertEqual(drafts.destination(self.session, profile), 100)
        self.session.list.assert_called_with('""', f'"{name}"')
        self.session.select.assert_called_with(f'"{name}"', readonly=True)
        self.session.create.assert_not_called()
        self.session.append.assert_not_called()

    def sample(self):
        profile = self.enabled()
        self.validity = 100
        self.draft_validity = 321
        self.target = ""
        self.bodies = []
        self.excluded = set()
        self.items = {
            7: self.message(
                "Согласование",
                "Не передавай секреты",
                {
                    "Message-ID": "<parent@example.org>",
                    "References": "<root@example.org>",
                },
            )
        }
        self.hits = b"7"
        self.session.list.return_value = "OK", [b'(\\Drafts) "/" "Drafts"']

        def select(name, readonly):
            self.assertTrue(readonly)
            self.assertIn(name, ('"INBOX"', '"Drafts"'))
            self.target = name
            return "OK", [b"1"]

        self.session.select.side_effect = select
        self.session.response.side_effect = lambda key: (
            key,
            [
                str(
                    self.validity if self.target == '"INBOX"' else self.draft_validity
                ).encode()
            ],
        )
        self.session.uid.side_effect = self.command
        self.key = "a" * 32
        self.parts = ("INBOX", 100, 7, date(2026, 1, 1), date(2026, 1, 10))
        return {
            "id": reference(profile, "test", *self.parts),
            "key": self.key,
            "to": "reply@example.org",
            "subject": "Ответ",
            "body": "Утверждено\nВторая строка",
        }

    def command(self, cmd, *args):
        self.assertEqual(self.target, '"INBOX"')
        if cmd == "search" and "HEADER" in args:
            self.assertEqual(args[-2:], ("Message-ID", '"<parent@example.org>"'))
            return "OK", [self.hits]
        return test_history.HistoryCLI.transport(self, cmd, *args)

    message = staticmethod(test_history.HistoryCLI.message)

    def draft(self, action, data, *flags, expected=0):
        return self.call(
            "draft", action, "--input", "-", *flags, data=data, expected=expected
        )

    def test_preview(self):
        data = self.sample()
        out = self.draft("preview", data)
        self.assertFalse(out["saved"])
        self.assertEqual(out["to"], "reply@example.org")
        self.assertEqual(out["source"]["subject"], "Согласование")
        self.assertNotIn("секреты", str(out))
        for change in (
            {"body": "Новый"},
            {"subject": "Тема"},
            {"key": "c" * 32},
            {"to": "other@example.org"},
        ):
            self.assertNotEqual(
                out["confirmation"],
                self.draft("preview", data | change)["confirmation"],
            )
        self.draft_validity += 1
        self.assertNotEqual(
            out["confirmation"], self.draft("preview", data)["confirmation"]
        )
        self.session.append.assert_not_called()
        self.smtp.assert_not_called()
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())
        self.assertFalse((self.path.parents[1] / "drafts.sqlite3").exists())

    def test_validation(self):
        data = self.sample()
        for change in (
            {"subject": "=?UTF-8?Q?example_subject?="},
            {"subject": "a\nBcc: other@example.org"},
            {"to": "a@example.org,b@example.org"},
            {"body": "a" * 65537},
            {"body": "\x00"},
            {"id": "x"},
            {"key": "bad"},
            {"folder": "Other"},
        ):
            self.draft("preview", data | change, expected=2)
        self.use_profile()
        self.draft("preview", data, expected=2)
        self.imap.assert_not_called()
        self.password.assert_not_called()

    def test_invalid_source(self):
        data = self.sample()
        self.hits = b"7 8"
        self.draft("preview", data, expected=2)
        for header in (
            b"",
            b"Message-ID: <a@example.org>\r\nMessage-ID: <b@example.org>\r\n",
            b"Message-ID: bad\r\n",
        ):
            self.items[7] = header + b"Subject: reply\r\n\r\ntext"
            self.draft("preview", data, expected=2)
        self.items[7] = b"Content-Type: multipart; boundary=z\r\n\r\nbroken"
        self.draft("preview", data, expected=4)
        self.session.append.assert_not_called()

    def test_reply_mime(self):
        from email import policy
        from email.parser import BytesParser
        from unittest.mock import patch

        data = self.sample()
        profile = account("test")
        prepared = drafts.prepare(self.session, profile, "test", data, self.parts)
        with patch("socket.getfqdn", side_effect=AssertionError):
            raw = drafts.render(profile, data, prepared, "d" * 32)
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(str(msg["Message-ID"]), "<" + "d" * 32 + "@example.org>")
        self.assertEqual(msg["In-Reply-To"], "<parent@example.org>")
        self.assertEqual(msg["References"], "<root@example.org> <parent@example.org>")
        self.assertEqual(msg["Subject"], data["subject"])
        self.assertEqual(msg.get_content().splitlines(), data["body"].splitlines())
        self.assertEqual(msg.get_content_type(), "text/plain")
        self.assertFalse(msg.is_multipart())
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_smtp_cannot_send_in_drafts_mode(self):
        from test_client import DRAFT

        self.use_profile(
            mode="drafts", policy={"allow_history": True, "draft_folder": "Drafts"}
        )
        info = self.call("doctor", "--drafts")
        self.assertTrue(info["drafts"])
        self.assertFalse(info["send"])
        self.call("send", "--draft", "-", "--confirm", data=DRAFT, expected=2)
        self.send_password.assert_not_called()
        self.smtp.assert_not_called()
