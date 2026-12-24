"""Offline contract of send, including transport failure after DATA."""

from email import policy
from email.parser import BytesParser
import io
import json
from pathlib import Path
import smtplib
import unittest
from unittest.mock import patch

import test_contract
from agent_mail.cli import emit as cli_emit
from test_client import DRAFT, PROFILE


class SendFilesTest(unittest.TestCase):
    setUp = test_contract.ContractTest.setUp
    call = test_contract.ContractTest.call
    command = ("send", "--draft", "-")

    def draft(self):
        names = ["Авансовый отчёт 17.xlsx", "Папка чеков/Чек за такси № 5.pdf"]
        for n, content in zip(names, (b"PK\x03\x04xlsx", b"%PDF-1.7\x00")):
            path = Path(n)
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
        return dict(
            DRAFT, cc=["copy@example.org", "review@example.org"], attachments=names
        )

    def test_preview_legacy_and_unicode(self):
        self.assertEqual(
            self.call(*self.command, data=DRAFT),
            {"sent": False, "from": PROFILE["account"], **DRAFT},
        )
        draft = self.draft()
        draft["attachments"][0] = str(Path(draft["attachments"][0]).absolute())
        out = self.call(*self.command, data=draft)
        self.assertEqual(
            out,
            {
                "sent": False,
                "from": PROFILE["account"],
                **draft,
                "attachments": [Path(n).name for n in draft["attachments"]],
            },
        )
        self.assertEqual(
            self.call(*self.command, data=dict(DRAFT, cc=[], attachments=[]))["cc"], []
        )
        self.smtp.assert_not_called()
        self.send_password.assert_not_called()

    def test_file_draft_uses_its_parent(self):
        draft = self.draft()
        draft["attachments"] = ["Чек за такси № 5.pdf"]
        path = Path("Папка чеков") / "Письмо с копиями.json"
        path.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
        out = self.call("send", "--draft", str(path))
        self.assertEqual(out["attachments"], draft["attachments"])
        self.smtp.assert_not_called()

    def test_smtp_mime_and_envelope(self):
        draft = self.draft()
        client = self.smtp.return_value.__enter__.return_value
        client.send_message.return_value = {}
        out = self.call(*self.command, "--confirm", data=draft)
        self.assertTrue(out["sent"])
        client.send_message.assert_called_once()
        envelope = client.send_message.call_args
        self.assertEqual(
            envelope.kwargs,
            dict(from_addr=PROFILE["account"], to_addrs=[DRAFT["to"], *draft["cc"]]),
        )
        msg = BytesParser(policy=policy.default).parsebytes(
            envelope.args[0].as_bytes(policy=policy.SMTP)
        )
        self.assertEqual(str(msg["To"]), DRAFT["to"])
        self.assertEqual([x.addr_spec for x in msg["Cc"].addresses], draft["cc"])
        self.assertIsNone(msg["Bcc"])
        self.assertEqual(msg.get_body().get_content().strip(), DRAFT["body"])
        files = list(msg.iter_attachments())
        self.assertEqual(
            [p.get_content_type() for p in files],
            [
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "application/pdf",
            ],
        )
        for part, path in zip(files, draft["attachments"]):
            self.assertEqual(part.get_filename(), Path(path).name)
            self.assertEqual(part.get_payload(decode=True), Path(path).read_bytes())

    def test_reject_before_network(self):
        draft = self.draft()
        for change in (
            {"cc": "copy@example.org"},
            {"cc": [None]},
            {"cc": [DRAFT["to"].upper()]},
            {"cc": ["a@b.org", "A@b.org"]},
            {"cc": ["x@b.org\r\nBcc: other@b.org"]},
            {"cc": ["x@b.org,y@b.org"]},
            {"bcc": []},
            {"attachments": "file"},
            {"attachments": [False]},
            {"attachments": [""]},
            {"attachments": ["Папка чеков"]},
            {"attachments": [draft["attachments"][0], "hidden-test-value.pdf"]},
            {"attachments": [r"\\example.invalid\test\hidden-test-value"]},
            {"attachments": ["NUL"]},
            {"attachments": ["C:relative"]},
            {"attachments": ["receipt.pdf:secret"]},
            {"attachments": ["a\r\nb.txt"]},
        ):
            with self.subTest(change=change):
                for args in ([], ["--confirm"]):
                    self.call(*self.command, *args, data=draft | change, expected=2)
        with patch("agent_mail.delivery.MAX_BYTES", 12):
            self.call(*self.command, "--confirm", data=draft, expected=2)
        self.smtp.assert_not_called()
        self.send_password.assert_not_called()

    def test_confirm_rechecks_files(self):
        draft = self.draft()
        self.call(*self.command, data=draft)
        Path(draft["attachments"][-1]).unlink()
        self.call(*self.command, "--confirm", data=draft, expected=2)
        self.smtp.assert_not_called()
        self.send_password.assert_not_called()

    def test_partial_unknown_and_refused(self):
        draft = self.draft()
        denied = {draft["cc"][1]: (550, b"hidden-test-value")}
        client = self.smtp.return_value.__enter__.return_value
        for outcome, code, state in (
            (denied, 5, "partial"),
            ({draft["to"]: (550, b"hidden-test-value")}, 5, "partial"),
            (smtplib.SMTPServerDisconnected("hidden-test-value"), 5, "unknown"),
            (TimeoutError("hidden-test-value"), 5, "unknown"),
            (smtplib.SMTPRecipientsRefused(denied), 4, "refused"),
            (smtplib.SMTPDataError(554, b"hidden-test-value"), 4, "refused"),
            (smtplib.SMTPDataError(-1, b"hidden-test-value"), 5, "unknown"),
            (smtplib.SMTPDataError(350, b"hidden-test-value"), 5, "unknown"),
        ):
            client.send_message.reset_mock()
            client.send_message.side_effect = [outcome]
            with patch("agent_mail.cli.emit", wraps=cli_emit) as emit:
                self.call(*self.command, "--confirm", data=draft, expected=code)
            error = emit.call_args.args[0]
            self.assertEqual(error["state"], state)
            self.assertNotIn("@", json.dumps(error))
            if state == "partial":
                self.assertEqual(
                    error["refused_indices"], [2] if outcome == denied else [0]
                )
            client.send_message.assert_called_once()

    def test_quit_failure_does_not_change_known_outcome(self):
        conn = self.smtp.return_value
        conn.__exit__.side_effect = smtplib.SMTPResponseException(
            500, b"hidden-test-value"
        )
        conn.__enter__.return_value.send_message.return_value = {}
        self.assertTrue(
            self.call(*self.command, "--confirm", data=self.draft())["sent"]
        )
        conn.__enter__.return_value.send_message.return_value = {
            DRAFT["to"]: (550, b"hidden-test-value")
        }
        self.call(*self.command, "--confirm", data=self.draft(), expected=5)

    def test_smtplib_wire_with_partial_rcpt(self):
        # Exercise real smtplib serialization and RCPT handling offline.
        client = smtplib.SMTP(local_hostname="offline.example.org")
        client.helo_resp = b"offline"
        self.smtp.return_value.__enter__.return_value = client
        draft = self.draft()
        with (
            patch.object(client, "login"),
            patch.object(client, "mail", return_value=(250, b"OK")),
            patch.object(
                client,
                "rcpt",
                side_effect=[(250, b"OK"), (550, b"hidden-test-value"), (250, b"OK")],
            ) as rcpt,
            patch.object(client, "data", return_value=(250, b"OK")) as submit,
            patch("agent_mail.cli.emit", wraps=cli_emit) as emit,
        ):
            self.call(*self.command, "--confirm", data=draft, expected=5)
        self.assertEqual(
            [x.args[0] for x in rcpt.call_args_list], [draft["to"], *draft["cc"]]
        )
        self.assertEqual(emit.call_args.args[0]["refused_indices"], [1])
        submit.assert_called_once()
        raw = submit.call_args.args[0]
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(
            [x.get_filename() for x in msg.iter_attachments()],
            [Path(x).name for x in draft["attachments"]],
        )
        self.assertNotIn(str(Path.cwd()).encode(), raw)

    def test_invalid_reply_after_data_is_unknown(self):
        client = smtplib.SMTP(local_hostname="offline.example.org")
        client.helo_resp = b"offline"
        self.smtp.return_value.__enter__.return_value = client
        with (
            patch.object(client, "login"),
            patch.object(client, "mail", return_value=(250, b"OK")),
            patch.object(client, "rcpt", return_value=(250, b"OK")),
            patch.object(client, "send") as transmit,
            patch.object(
                client,
                "file",
                io.BytesIO(b"354 go\r\nbad hidden-test-value\r\n250 reset\r\n"),
            ),
            patch("agent_mail.cli.emit", wraps=cli_emit) as emit,
        ):
            self.call(*self.command, "--confirm", data=self.draft(), expected=5)
        self.assertEqual(emit.call_args.args[0]["state"], "unknown")
        self.assertEqual(
            sum(
                isinstance(c.args[0], bytes) and c.args[0].endswith(b"\r\n.\r\n")
                for c in transmit.call_args_list
            ),
            1,
        )
