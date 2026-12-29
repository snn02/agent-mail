import base64
import hashlib
import itertools
import os
import unittest
from email.message import EmailMessage
from email.policy import SMTP
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import test_history
from agent_mail import attachments
from agent_mail.settings import Problem

NAME = "Отчёт за май.zip"
OUTPUT = "проект 2/мой отчёт.zip"


def report():
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr("data", bytes(range(256)))
    return buf.getvalue()


def email(names):
    msg = EmailMessage(policy=SMTP)
    msg["From"] = "demo@example.org"
    msg["Subject"] = "report"
    msg.set_content("private")
    for n in names:
        msg.add_attachment(
            report() if n == NAME else b"other",
            maintype="application",
            subtype="zip",
            filename=n,
        )
    return msg


class AttachmentTests(unittest.TestCase):
    fixture = test_history.HistoryCLI
    setUp = fixture.setUp
    tearDown = fixture.tearDown
    call = fixture.call
    use_profile = fixture.use_profile
    fake = fixture.fake
    search = fixture.search
    transport = fixture.transport

    def init(self, names=(NAME,), **policy):
        self.msg = email(names)
        raw = self.msg.as_bytes()
        self.fake({1: raw, 2: raw}, allow_attachments=True, **policy)
        self.rows = self.search()["messages"]
        self.key = self.rows[0]["id"]
        self.imap.reset_mock()

    def save(self, code=0, name=NAME, path=OUTPUT, key=None):
        return self.call(
            "attachment",
            "--id",
            key or self.key,
            "--name",
            name,
            "--out",
            path,
            expected=code,
        )

    def listing(self, code=0):
        return self.call("attachment", "--id", self.key, "--list", expected=code)

    def test_list(self):
        self.init((NAME, "second.pdf", NAME))
        self.assertEqual(
            self.listing(),
            {
                "attachments": [
                    {"name": NAME, "ambiguous": True},
                    {"name": "second.pdf", "ambiguous": False},
                ]
            },
        )
        self.assertFalse(list(self.other.iterdir()))
        self.assertFalse(list(self.path.parents[1].glob("*.sqlite3")))
        self.init(())
        self.assertEqual(self.listing(), {"attachments": []})
        self.init(("../no",))
        self.listing(4)
        self.init(tuple(f"{i}.zip" for i in range(101)))
        self.listing(4)

    def test_list_guards(self):
        self.init()
        for args in (
            [],
            ["--name", NAME],
            ["--list", "--out", OUTPUT],
            ["--list", "--name", NAME],
        ):
            self.call("attachment", "--id", self.key, *args, expected=2)
        for settings in (
            {"allow_history": True, "allow_raw_messages": True},
            {"allow_attachments": True},
        ):
            self.use_profile(policy=settings)
            self.listing(2)
        self.imap.assert_not_called()
        self.init()
        self.excluded.add(2)
        self.listing(4)
        self.assertFalse(self.bodies)

    def test_roundtrip(self):
        for raw in (False, True):
            self.init(("other.bin", NAME), allow_raw_messages=raw)
            self.assertEqual([r["seen"] for r in self.rows], [True, False])
            for row in self.rows:
                expected = self.msg.get_payload(2).get_payload(decode=True)
                self.assertEqual(
                    self.save(key=row["id"]),
                    {
                        "size": len(expected),
                        "sha256": hashlib.sha256(expected).hexdigest(),
                    },
                )
                self.assertEqual(Path(OUTPUT).read_bytes(), expected)
                Path(OUTPUT).unlink()
            self.assertEqual(self.bodies, [2, 1])
            self.assertEqual(self.search()["messages"], self.rows)
            self.assertFalse(list(self.path.parents[1].glob("*.sqlite3")))

    def test_rights(self):
        self.init()
        for h, a, r in itertools.product((False, True), repeat=3):
            self.use_profile(
                policy={
                    "allow_history": h,
                    "allow_attachments": a,
                    "allow_raw_messages": r,
                }
            )
            result = self.call("doctor", "--attachments")
            self.assertEqual(result["raw"], r)
            self.assertEqual("warning" in result, r)
            self.assertEqual(result["attachments"], h and a)
            if not (h and a):
                self.save(2)
        for invalid in ("yes", 1, None, []):
            self.use_profile(policy={"allow_attachments": invalid})
            self.call("doctor", "--attachments", expected=2)
        self.use_profile(policy={"allow_history": True, "allow_raw_messages": True})
        self.save(2)
        self.imap.assert_not_called()

    def test_recheck(self):
        self.init()
        self.save(2, key="c" + self.key[1:])
        self.use_profile(
            policy={
                "allow_history": True,
                "allow_attachments": True,
                "allowed_read_folders": ["Other"],
            }
        )
        self.save(2)
        self.imap.assert_not_called()
        self.init()
        self.validity += 1
        self.save(4)
        self.validity -= 1
        self.excluded.add(2)
        self.save(4)
        self.excluded.clear()
        self.items[2] = OSError()
        self.save(4)
        self.assertFalse(self.bodies)
        self.assertFalse(Path(OUTPUT).exists())

    def test_names_and_encoding(self):
        self.init()
        self.save(4, name="отчёт за май.zip")
        self.init((NAME, NAME))
        self.save(4)
        self.init()
        self.msg.get_payload(1).set_payload("bm90 a valid encoding!")
        self.items[2] = self.msg.as_bytes()
        self.save(4)
        self.init()
        self.msg.get_payload(1).replace_header(
            "Content-Disposition", 'inline; filename="pic.png"'
        )
        self.msg.add_attachment(email([NAME]))
        self.items[2] = self.msg.as_bytes()
        self.save(4)
        self.save(4, name="pic.png")
        self.assertFalse(Path(OUTPUT).exists())

    def test_local_validation(self):
        self.init()
        for bad in (
            "..",
            "../test",
            "x/../../file",
            str(Path.cwd() / "abs"),
            r"\\example.test\share\x",
            "file:stream",
            "CON.txt",
            "LPT².bin",
            "dir/",
            "a.",
            r"\\?\C:\file",
            "bad\nname",
            "*.zip",
        ):
            self.save(2, path=bad)
        self.save(2, name="../evil")
        self.save(1, path="missing/file")
        Path(OUTPUT).write_bytes(b"old")
        self.save(2)
        self.assertEqual(Path(OUTPUT).read_bytes(), b"old")
        self.imap.assert_not_called()

    def test_reparse_parent(self):
        self.init()
        info = self.other.lstat()
        from types import SimpleNamespace

        original = Path.lstat

        def redirected(path):
            if path == self.other:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=1024)
            return original(path)

        with patch.object(Path, "lstat", redirected):
            self.save(2)
        self.imap.assert_not_called()

    def test_failed_flush_and_close(self):
        from contextlib import contextmanager
        from tempfile import NamedTemporaryFile

        self.init()

        @contextmanager
        def fail(**kw):
            with NamedTemporaryFile(**kw) as file:
                if stage == "flush":
                    with patch.object(file, "flush", side_effect=OSError):
                        yield file
                else:
                    yield file
            if stage == "close":
                raise OSError

        for stage in ("flush", "close"):
            with (
                self.subTest(stage=stage),
                patch("agent_mail.attachments.tempfile.NamedTemporaryFile", fail),
            ):
                self.save(1)
                self.assertEqual(list(self.other.iterdir()), [])

    def test_failed_write(self):
        self.init()
        with patch("agent_mail.attachments.os.fsync", side_effect=OSError):
            self.save(1)
        self.assertEqual(list(self.other.iterdir()), [])

    def test_race(self):
        self.init()
        fn = "rename" if os.name == "nt" else "link"
        original = getattr(os, fn)

        def compete(tmp, target):
            target.write_bytes(b"existing")
            original(tmp, target)

        with patch.object(os, fn, side_effect=compete):
            self.save(2)
        self.assertEqual(Path(OUTPUT).read_bytes(), b"existing")
        self.assertEqual(list(self.other.iterdir()), [Path(OUTPUT).absolute()])

    def test_standard_with_inline_and_duplicate_name(self):
        self.init((NAME, "preview.png"))
        part = self.msg.get_payload(2)
        part.replace_header("Content-Disposition", 'inline; filename="preview.png"')
        self.items[2] = self.msg.as_bytes()
        self.assertEqual(
            self.listing(), {"attachments": [{"name": NAME, "ambiguous": False}]}
        )
        self.save()
        previous = Path(OUTPUT).read_bytes()
        self.save(2)
        self.assertEqual(Path(OUTPUT).read_bytes(), previous)
        self.assertEqual(self.bodies, [2, 2])

    def test_standard_parameter_and_continuation_agree(self):
        header = (
            b"Content-Type: application/zip; name*=utf-8''%D0%90.zip\r\n"
            b"Content-Disposition: attachment;\r\n filename*0*=utf-8''%D0%90;\r\n filename*1*=.zip\r\n\r\nabc"
        )
        self.assertEqual(attachments.extract(header, "А.zip"), b"abc")

    def test_mime_parameters(self):
        for fields in (
            b'Content-Disposition: attachment; filename="a.zip"; FILENAME="b.zip"',
            b'Content-Disposition: attachment; filename="a.zip"\r\nContent-Type: application/zip; name="a.zip"; NAME="b.zip"',
            b'Content-Disposition: attachment; filename="a.zip"\r\nContent-Type: application/zip; name="b.zip"',
        ):
            with self.assertRaises(Problem):
                attachments.extract(fields + b"\r\n\r\nabc", "a.zip")
        long = "Файл" * 20 + ".zip"
        raw = email([long]).as_bytes()
        self.assertIn(b"filename*1*", raw)
        self.assertEqual(attachments.extract(raw, long), b"other")

    def test_mime_rejections_do_not_write(self):
        self.init()
        for header in (
            "filename=report.zip; FILENAME=report.zip",
            "filename=report.zip; filename*1=.txt",
            "filename*0=report; filename*2=.zip",
            r'filename="..\file.zip"',
            "filename=report.zip\r\nContent-Type: application/zip; name=report; name*1=.zip",
            "filename=report.zip; filename*=utf-8''other.zip",
            "filename*=utf-8''..%5Cescape.zip",
            "filename*=utf-8''file%3Astream",
            "filename*=utf-8''file%00.zip",
            "filename*=utf-8''%EF%BF%BD.zip",
            'filename=" report.zip "',
            'filename="CON.zip"',
            'filename="report.zip"\r\nContent-Disposition: attachment; filename=report.zip',
        ):
            with self.subTest(header=header):
                self.items[2] = (
                    "Content-Disposition: attachment; " + header + "\r\n\r\nabc"
                ).encode()
                self.listing(4)
                self.save(4, name="report.zip")
                self.assertEqual(list(self.other.iterdir()), [])

    def test_quoted_words(self):
        self.init()
        payload = report()

        def word(text):
            return "=?utf-8?B?" + base64.b64encode(text.encode()).decode() + "?="

        for n, value in enumerate(
            (
                word(NAME),
                word("Отчёт ") + "\r\n " + word("за май.zip"),
                word("Отчёт за май") + ".zip",
                "=?windows-1251?Q?=CE=F2=F7=B8=F2_=E7=E0_=EC=E0=E9.zip?=",
            )
        ):
            with self.subTest(n=n):
                headers = (
                    f'Content-Type: application/zip; name="{value}"\r\n'
                    f'Content-Disposition: attachment;\r\n filename="{value}"; size=172\r\n'
                    "Content-Transfer-Encoding: base64\r\n\r\n"
                )
                self.items[2] = headers.encode() + base64.b64encode(payload)
                self.assertEqual(
                    self.listing(),
                    {"attachments": [{"name": NAME, "ambiguous": False}]},
                )
                self.save()
                self.assertEqual(Path(OUTPUT).read_bytes(), payload)
                Path(OUTPUT).unlink()

    def test_quoted_words_reject(self):
        self.init()
        for value in (
            "=?utf-8?b?!!!!?=",
            "=?utf-8?q?aa=XX?=",
            "=?utf-8?q?=FF?=",
            "=?utf-8?q?file=3Astream?=",
            "=?utf-8?q?=2E=2E=2Ffile?=",
            "=?utf-8?q?file=0A.zip?=",
            "=?utf-8?b?Lw==?=",
            "=?utf-8?q?foo?= suffix",
            "=?unknown?q?foo?=",
            '=?utf-8?q?file.zip?="; FILENAME="other.zip',
            '=?utf-8?q?file.zip?="; comment="=?utf-8?q?foo?=',
        ):
            with self.subTest(value=value):
                self.items[2] = (
                    f'Content-Disposition: attachment; filename="{value}"\r\n\r\nabc'.encode()
                )
                self.listing(4)
                self.save(4)
                self.assertFalse(Path(OUTPUT).exists())

    def test_private_diagnostics(self):
        import io
        import json
        from contextlib import redirect_stdout, redirect_stderr
        from agent_mail.cli import main

        self.init()
        for header, reason in (
            ("Content-Type: multipart/mixed; boundary=hidden_marker", "Структура"),
            (
                "Content-Disposition: attachment; filename=hidden_marker\r\nContent-Disposition: attachment",
                "заголовок MIME",
            ),
            (
                'Content-Disposition: attachment; filename="../hidden_marker"',
                "Имя вложения",
            ),
            (
                'Content-Disposition: attachment; filename="=?utf-8?B?hidden_marker?="',
                "Имя вложения",
            ),
            (
                "Content-Disposition: attachment; filename=report.zip\r\nContent-Transfer-Encoding: base64",
                "Данные вложения",
            ),
        ):
            self.items[2] = (header + "\r\n\r\nhidden_marker!").encode()
            modes = [["--name", "report.zip", "--out", OUTPUT]]
            if reason != "Данные вложения":
                modes.append(["--list"])
            for flags in modes:
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main(
                        ["attachment", "--account", "test", "--id", self.key, *flags]
                    )
                self.assertEqual(code, 4)
                self.assertEqual(out.getvalue(), "")
                obj = json.loads(err.getvalue())
                self.assertEqual(set(obj), {"error", "code"})
                self.assertEqual(obj["code"], 4)
                self.assertIn(reason, obj["error"])
                for secret in ("hidden_marker", "report.zip", self.key, OUTPUT):
                    self.assertNotIn(secret, err.getvalue())
                self.assertFalse(Path(OUTPUT).exists())

    def test_quoted_words_conflicting_headers(self):
        self.init()
        self.items[2] = (
            b'Content-Type: application/zip; name="other.zip"\r\n'
            b'Content-Disposition: attachment; filename="=?utf-8?q?file.zip?="\r\n\r\nabc'
        )
        self.listing(4)
        for name in ("file.zip", "other.zip"):
            self.save(4, name=name)
            self.assertFalse(Path(OUTPUT).exists())

    def test_unsafe_mime(self):
        for raw in [
            email(["../report"]).as_bytes(),
            email([NAME])
            .as_bytes()
            .replace(
                b"Content-Disposition:",
                b"Content-Disposition: attachment\r\nContent-Disposition:",
            ),
        ]:
            with self.assertRaises(Problem):
                attachments.extract(raw, NAME)
