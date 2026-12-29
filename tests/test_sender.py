"""From is a filter, never the source of a draft recipient."""

from email import policy
from email.parser import BytesParser
import unittest

import test_contract
import test_drafts
import test_history
from agent_mail.inbox import sender_address

USER = "user@example.org"
QUOTED = '"=?UTF-8?B?VGVzdA==?=" <user@example.org>'
GOOD = [
    USER,
    "Example <user@example.org>",
    '"Example, User" <user@example.org>',
    "=?utf-8?B?0K/RgA==?= <user@example.org>",
    QUOTED,
    '"=?utf-8?q?=D0=AF?=" <user@example.org>',
    '"=?windows-1251?q?=DF?=" <user@example.org>',
    '"=?utf-8?q?=D0=AF?=\r\n =?UTF-8?B?0YA=?="\r\n <user@example.org>',
]
AMBIGUOUS = (
    "Team: user@example.org;",
    "user@example.org\r\nFrom: other@example.org",
    '"other@example.org" <user@example.org>',
)
BAD = [
    "",
    "broken@",
    '"user"@example.org',
    "user (comment)@example.org",
    '"user@example.org" <user@example.org>',
    "user@example.org, b@example.org",
    "Team: user@example.org;",
    "user@example.org\r\nFrom: other@example.org",
    USER + "\r\nFrom: " + USER,
    '"other@example.org" <user@example.org>',
    "=?utf-8?q?other=40example.org?= <user@example.org>",
    '"=?utf-8?q?other=40example.org?=" <user@example.org>',
    '"=?utf-8?q?x=0A?=" <user@example.org>',
    '"=?utf-8?b?!!!!?=" <user@example.org>',
    '"=?utf-8?q?bad=XX?=" <user@example.org>',
    '"=?utf-8?q?bad=FF?=" <user@example.org>',
    '"=?utf-8?q?x?=" <user@@example.org>',
    QUOTED + ", <bad@example.org>",
    QUOTED + " (bad@example.org)",
    QUOTED + " junk",
    QUOTED.replace("UTF-8", "unknown"),
    QUOTED.replace("user@", "user..@"),
    '"=?utf-8?q?x?=" <user@example.org> (extra)',
    "=?utf-8?q?user=40example.org?=",
    "user@example.org (other@example.org)",
]


def replace_sender(data, value):
    return data.replace(b"From: user@example.org", b"From: " + value.encode())


def incomplete():
    valid = ("From: " + QUOTED).encode()
    for bad in (b"Malformed\r\nFrom: other@example.org", b"From : other@example.org"):
        yield b"Subject: Report\r\n" + valid + b"\r\n" + bad
    yield b"From : other@example.org\r\n" + valid + b"\r\nSubject: Report"


class SenderTest(unittest.TestCase):
    def test_examples(self):
        for value in GOOD + BAD:
            with self.subTest(value=value):
                msg = BytesParser(policy=policy.default).parsebytes(
                    ("From: " + value + "\r\n\r\n").encode()
                )
                self.assertEqual(sender_address(msg), USER if value in GOOD else "")

    def test_mime_cyrillic_display(self):
        from email.message import EmailMessage

        m = EmailMessage(policy=policy.SMTP)
        m["From"] = "Иван Петров <user@example.org>"
        msg = BytesParser(policy=policy.default).parsebytes(m.as_bytes())
        self.assertEqual(sender_address(msg), USER)


class SearchTest(unittest.TestCase):
    setUp = test_contract.ContractTest.setUp
    use_profile = test_contract.ContractTest.use_profile
    call = test_contract.ContractTest.call
    fake = test_history.HistoryCLI.fake
    transport = test_history.HistoryCLI.transport
    message = staticmethod(test_history.HistoryCLI.message)
    tearDown = test_history.HistoryCLI.tearDown

    def test_incomplete_history(self):
        for raw in incomplete():
            self.fake({1: raw + b"\r\n\r\nprivate"})
            result = self.call(
                "search",
                "--config",
                "-",
                "--diagnostics",
                data={"from": USER},
                expected=6,
            )
            self.assertFalse(result["messages"])
            self.assertTrue(result["errors"])
            self.assertFalse(self.bodies)

    def test_only_exact(self):
        self.fake(
            {
                i: replace_sender(self.message("Report"), value)
                for i, value in enumerate((QUOTED, *AMBIGUOUS), 1)
            }
        )
        query = {"from": USER.upper()}
        normal = self.call("search", "--config", "-", data=query)
        result = self.call("search", "--config", "-", "--diagnostics", data=query)
        self.assertEqual(result.pop("diagnostics")["invalid_from"], 3)
        self.assertEqual(result, normal)
        self.assertEqual([x["from"] for x in result["messages"]], [USER])
        self.assertFalse(self.bodies)
        key = result["messages"][0]["id"]
        self.assertEqual(self.call("get", "--id", key)["message"]["from"], USER)


class ReportTest(unittest.TestCase):
    setUp = test_contract.ContractTest.setUp
    call = test_contract.ContractTest.call

    def test_incomplete_headers_do_not_fetch(self):
        for raw in incomplete():
            # Mailbox returns bytes before the LF-only separator.
            self.mail.raw = raw + b"\n\nprivate"
            for cmd in ("preview", "read"):
                result = self.call(
                    cmd, "--config", "-", data={"from": USER}, expected=6
                )
                self.assertFalse(result["messages"])
                self.assertTrue(result["errors"])
            self.assertFalse(self.mail.body_calls)

    def test_daily_report(self):
        source = self.mail.raw.replace(
            b"Example <robot@example.org>", b"user@example.org"
        )
        query = {
            "filters": [{"id": "daily", "from": USER, "subject": "отчёт"}],
            "select": "daily",
        }
        for value in (*AMBIGUOUS, QUOTED.replace("user@", "other@")):
            self.mail.raw = replace_sender(source, value)
            self.assertFalse(self.call("read", "--config", "-", data=query)["messages"])
        self.mail.raw = replace_sender(source, QUOTED)
        preview = self.call("preview", "--config", "-", data=query)
        self.assertEqual(preview["messages"][0]["from"], USER)
        self.assertEqual(self.mail.body_calls, 0)
        row = self.call("read", "--config", "-", "--raw", "--defer-ack", data=query)[
            "messages"
        ][0]
        self.assertEqual((row["from"], row["filter"]), (USER, "daily"))
        self.call("ack", "--input", "-", data={"receipts": [row["receipt"]]})
        self.assertFalse(self.call("read", "--config", "-", data=query)["messages"])
        self.smtp.assert_not_called()


class ReplyTest(unittest.TestCase):
    setUp = test_drafts.DraftTest.setUp
    use_profile = test_drafts.DraftTest.use_profile
    call = test_drafts.DraftTest.call
    enabled = test_drafts.DraftTest.enabled
    sample = test_drafts.DraftTest.sample
    message = staticmethod(test_drafts.DraftTest.message)
    command = test_drafts.DraftTest.command
    draft = test_drafts.DraftTest.draft

    def test_explicit_recipient(self):
        data = self.sample()
        raw = self.items[7]
        for value in (QUOTED, *AMBIGUOUS):
            self.items[7] = replace_sender(raw, value)
            out = self.draft("preview", data)
            self.assertEqual(out["source"]["from"], USER if value == QUOTED else "")
            self.assertEqual(out["to"], "reply@example.org")
        self.session.append.assert_not_called()
        self.smtp.assert_not_called()
