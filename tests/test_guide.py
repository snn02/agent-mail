"""Exercise the published guide using isolated synthetic profiles and no real mail."""

import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import EmailMessage
from unittest.mock import patch

from agent_mail import cli, settings
from test_client import Mailbox


ROOT = Path(
    os.environ.get("GUIDE_TEST_ROOT", Path(__file__).resolve().parents[1])
).resolve()
GUIDE = ROOT / "docs/user-guide"
PROFILES = ROOT / "examples/profiles"
REQUESTS = ROOT / "examples/requests"
FOLDERS = {
    "read-only": "INBOX",
    "isolated-folder": "Agents",
    "support": "Support",
    "reports": "Reports",
    "drafts-only": "Support",
    "send-only": None,
}
ISOLATED = "isolated-folder"


class GuideTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = root / "agent-mail"
        self.accounts = self.home / "accounts"
        shutil.copytree(PROFILES, self.accounts)
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(root)}))
        self.addCleanup(os.chdir, Path.cwd())
        self.first = root / "Project A"
        self.second = root / "Проект Б"
        self.first.mkdir()
        self.second.mkdir()
        os.chdir(self.first)
        self.imap = self.enterContext(patch("agent_mail.inbox.imaplib.IMAP4_SSL"))
        self.smtp = self.enterContext(patch("agent_mail.delivery.smtplib.SMTP_SSL"))
        self.secret = self.enterContext(
            patch("agent_mail.inbox.password_from_windows", return_value="fake")
        )
        self.out_secret = self.enterContext(
            patch(
                "agent_mail.delivery.password_from_windows", side_effect=AssertionError
            )
        )
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError))

    def local_only(self):
        for spy in (self.imap, self.smtp, self.secret, self.out_secret):
            spy.assert_not_called()
        for db in ("receipts.sqlite3", "drafts.sqlite3"):
            self.assertFalse((self.home / db).exists())

    def call(self, cmd, profile, *args, data=None, code=0):
        stream = self.enterContext(
            io.TextIOWrapper(io.BytesIO(json.dumps(data).encode()))
        )
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "stdin", stream),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            status = cli.main([cmd, "--account", profile, *args])
        self.assertEqual(status, code, err.getvalue())
        payload, empty = (err, out) if code else (out, err)
        self.assertEqual(empty.getvalue(), "")
        result = json.loads(payload.getvalue())
        if code:
            self.assertEqual(result["code"], code)
        return result

    def test_summary_from_guide_and_skill(self):
        text = (GUIDE / "safety.md").read_text("utf8")
        skill = (ROOT / "skills/agent-mail/SKILL.md").read_text("utf8")
        match = re.search(
            r"^'(\{.*\})' \| & \$mail search --account support --config - --summary --pages 2$",
            text,
            re.M,
        )
        self.assertIsNotNone(match)
        self.assertIn(match[0], skill)
        self.assertIn("Не заменяй сводку обычным search", skill)
        self.assertIn("сервер мог пропустить письма даже при ненулевом matched", skill)
        data = json.loads(match[1])
        self.assertEqual(
            data,
            dict(
                folder="Support",
                subject="Report",
                since="2026-03-01",
                before="2026-03-08",
            ),
        )
        session = self.imap.return_value
        session.login.return_value = ("OK", [b"ok"])
        session.select.return_value = ("OK", [b"1"])
        session.logout.return_value = ("BYE", [b"ok"])
        session.response.side_effect = lambda key: (key, [b"2"])

        def reply(cmd, *args):
            if cmd == "search":
                self.assertEqual(
                    args[3:],
                    ("UNDELETED", "SINCE", "01-Mar-2026", "BEFORE", "08-Mar-2026"),
                )
                return "OK", [b"1"]
            self.assertEqual(cmd, "fetch")
            self.assertIn("BODY.PEEK[HEADER.FIELDS", args[1])
            return "OK", [
                (
                    b"1 (UID 1 FLAGS () RFC822.SIZE 500",
                    b"From: reader@example.org\r\nSubject: Report test\r\n\r\n",
                ),
                b")",
            ]

        session.uid.side_effect = reply
        for directory in (self.first, self.second):
            os.chdir(directory)
            args = ("--config", "-", "--summary", "--pages", "2")
            self.call("search", "reports", *args, data={"folder": "Reports"}, code=2)
            result = self.call("search", "support", *args, data=data)
            self.assertEqual(
                result,
                dict(
                    pages=1,
                    matched=1,
                    different=0,
                    skipped=0,
                    reasons={},
                    stop="end",
                    server_filter=False,
                ),
            )
            session.select.assert_called_with('"Support"', readonly=True)
        self.assertEqual(self.imap.call_count, 2)
        self.smtp.assert_not_called()

    def test_examples_and_permissions(self):
        self.assertEqual({p.stem for p in PROFILES.glob("*.json")}, set(FOLDERS))
        self.assertEqual(
            {p.stem for p in REQUESTS.glob("*.json")}, set(FOLDERS) - {"send-only"}
        )
        for name, folder in FOLDERS.items():
            with self.subTest(name=name):
                rights = self.call("doctor", name, "--history", "--drafts")
                self.assertEqual(
                    rights,
                    dict(
                        mode={"send-only": "full", "drafts-only": "drafts"}.get(
                            name, "read-only"
                        ),
                        read=bool(folder),
                        raw=False,
                        history=name in ("support", "drafts-only"),
                        drafts=name == "drafts-only",
                        send=name == "send-only",
                        draft_local=True,
                        server_checked=False,
                    ),
                )
                profile = settings.account(name)
                if folder:
                    self.assertNotIn("smtp", profile)
                    self.assertEqual(
                        profile["policy"]["allowed_read_folders"], [folder]
                    )
                    query = settings.read_json(REQUESTS / (name + ".json"))
                    self.assertEqual(query, {"folder": folder, "limit": 5})
                    settings.authorize_read(profile, query, False)
                    self.call(
                        "read",
                        name,
                        "--config",
                        "-",
                        "--raw",
                        "--defer-ack",
                        data={"folder": folder},
                        code=2,
                    )
                    self.call(
                        "send",
                        name,
                        "--draft",
                        str(ROOT / "examples/draft.json"),
                        "--confirm",
                        code=2,
                    )
                else:
                    self.call("preview", name, "--config", "-", data={}, code=2)
        self.local_only()

    def test_refusals_before_credentials(self):
        for query in (
            {},
            {"folder": "INBOX"},
            {"folder": "Other"},
            {"folder": "Agents/Sub"},
        ):
            for cmd in ("preview", "read"):
                problem = self.call(cmd, ISOLATED, "--config", "-", data=query, code=2)
                self.assertIn("Папка запрещена", problem["error"])
        for cmd in ("get", "thread"):
            problem = self.call(cmd, ISOLATED, "--id", "invalid", code=2)
            self.assertIn("История недоступна", problem["error"])
        self.call("folders", ISOLATED, code=2)
        self.call(
            "search", "support", "--config", "-", data={"folder": "INBOX"}, code=2
        )
        problem = self.call(
            "draft", "support", "preview", "--input", "-", data={}, code=2
        )
        self.assertIn("Запись черновика запрещена профилем", problem["error"])
        problem = self.call(
            "draft", "drafts-only", "create", "--input", "-", data={}, code=2
        )
        self.assertIn("Для записи нужны create и --confirm", problem["error"])
        self.assertEqual(settings.label("&BBAEMwQ1BD0EQgRL-"), "Агенты")
        self.local_only()

    def test_local_files_without_smtp(self):
        path = self.first / "draft.local.json"
        shutil.copyfile(ROOT / "examples/draft-files.json", path)
        draft = json.loads(path.read_bytes())
        names = ["Авансовый отчёт 17.xlsx", "Чеки/Чек за такси № 5.pdf"]
        self.assertEqual(draft["attachments"], names)
        for name in names:
            file = self.first / name
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(b"synthetic")
        os.chdir(self.second)
        result = self.call("send", "send-only", "--draft", str(path))
        self.assertIs(result["sent"], False)
        self.assertEqual(result["cc"], draft["cc"])
        self.assertEqual(result["attachments"], [Path(n).name for n in names])
        self.local_only()

    def test_invalid_example(self):
        path = self.accounts / (ISOLATED + ".json")
        config = json.loads(path.read_bytes())
        config["policy"]["allow_history"] = "false"
        path.write_text(json.dumps(config), encoding="utf-8")
        self.call("doctor", ISOLATED, code=2)
        self.local_only()

    def test_preview_in_two_projects(self):
        message = EmailMessage()
        message["From"] = "robot@example.org"
        message["Subject"] = "Учебное обращение"
        message.set_content("Private body")
        mailbox = Mailbox()
        mailbox.raw = message.as_bytes()
        client = self.imap.return_value.__enter__.return_value
        client.login.return_value = ("OK", [b"ok"])
        client.select.return_value = ("OK", [b"1"])
        client.response.side_effect = mailbox.response
        client.uid.side_effect = mailbox.uid
        for project in (self.first, self.second):
            os.chdir(project)
            rows = self.call(
                "preview", ISOLATED, "--config", str(REQUESTS / "isolated-folder.json")
            )
            self.assertEqual(rows["errors"], [])
            (row,) = rows["messages"]
            self.assertEqual(row["subject"], message["Subject"])
            self.assertNotIn("body", row)
            client.select.assert_called_once_with('"Agents"', readonly=True)
            client.select.reset_mock()
            self.assertEqual(mailbox.body_calls, 0)
            with sqlite3.connect(self.home / "receipts.sqlite3") as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM received").fetchone()[0], 0
                )
            db.close()
            self.imap.reset_mock()
            self.secret.reset_mock()
            self.call(
                "preview", ISOLATED, "--config", "-", data={"folder": "Other"}, code=2
            )
            result = self.call(
                "send", "send-only", "--draft", str(ROOT / "examples/draft.json")
            )
            self.assertIs(result["sent"], False)
            for spy in (self.imap, self.smtp, self.secret, self.out_secret):
                spy.assert_not_called()

    def check_links(self, text, source):
        import posixpath

        for link in re.findall(r"\]\(([^)]+)\)", text):
            if link.startswith("https://github.com/snn02/agent-mail/"):
                continue
            path, _, anchor = link.partition("#")
            file = posixpath.normpath(
                posixpath.join(source.parent.relative_to(ROOT).as_posix(), path)
            )
            self.assertIn(file, self.members)
            if anchor:
                titles = re.findall(
                    r"^#+ (.+)$", (ROOT / file).read_text("utf-8"), re.M
                )
                self.assertIn(
                    anchor,
                    [
                        re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
                        for title in titles
                    ],
                )

    def test_navigation(self):
        self.members = {
            "CLI.md",
            "README.md",
            "examples/draft.json",
            "examples/draft-files.json",
        }
        for path in (PROFILES, REQUESTS, GUIDE):
            self.members.update(
                f.relative_to(ROOT).as_posix() for f in path.iterdir() if f.is_file()
            )
        start = GUIDE / "README.md"
        self.assertIn(
            "](docs/user-guide/README.md)", (ROOT / "README.md").read_text("utf-8")
        )
        self.assertIn(
            "docs/user-guide/README.md",
            (ROOT / "skills/agent-mail/SKILL.md").read_text("utf-8"),
        )
        for path in GUIDE.glob("*.md"):
            self.check_links(path.read_text("utf-8"), path)
            if path != start:
                self.assertIn("](" + path.name + ")", start.read_text("utf-8"))
        with self.assertRaises(AssertionError):
            self.check_links("[broken](../missing.md)", start)

    def test_diagnostics_in_two_projects(self):
        text = (GUIDE / "safety.md").read_text("utf8")
        match = re.search(
            r"^'(\{.*\})' \| & \$mail search --account support --config - --diagnostics$",
            text,
            re.M,
        )
        self.assertIsNotNone(match)
        query = json.loads(match[1])
        self.assertEqual(
            query,
            {
                "folder": "Support",
                "from": "user@example.org",
                "subject": "Report",
                "since": "2026-01-08",
                "before": "2026-01-09",
            },
        )
        session = self.imap.return_value.__enter__.return_value
        session.login.return_value = ("OK", [b"ok"])
        session.select.return_value = ("OK", [b"1"])
        session.response.side_effect = lambda key: (key, [b"2"])

        def uid(cmd, *args):
            if cmd == "search":
                self.assertEqual(
                    args[-4:], ("SINCE", "08-Jan-2026", "BEFORE", "09-Jan-2026")
                )
                return "OK", [b"1"]
            self.assertEqual(cmd, "fetch")
            self.assertIn("BODY.PEEK[HEADER.FIELDS", args[1])
            raw = (
                b"From: hidden@example.org, user@example.org\r\nSubject: Report\r\n\r\n"
            )
            return "OK", [(b"1 (UID 1 FLAGS () RFC822.SIZE 500", raw), b")"]

        session.uid.side_effect = uid
        for directory in (self.first, self.second):
            os.chdir(directory)
            page = self.call(
                "search", "support", "--config", "-", "--diagnostics", data=query
            )
            session.select.assert_called_with('"Support"', readonly=True)
            self.assertFalse(page["messages"] or page["errors"] or page["more"])
            self.assertEqual(
                page["diagnostics"],
                {"invalid_from": 1, "missing_from": 0, "different_from": 0},
            )
            self.assertNotIn("hidden", str(page))
        self.smtp.assert_not_called()
        session.append.assert_not_called()
        self.assertEqual(session.uid.call_count, 4)

    def test_examples_are_present(self):
        cases = {
            "README.md": [
                "& $mail --version",
                "& $mail doctor --account isolated-folder --history --drafts",
                "& $mail preview --account isolated-folder --config $query",
                r"$query = Join-Path $root 'bin\examples\requests\isolated-folder.json'",
            ],
            "profiles.md": [
                "& $mail doctor --account isolated-folder --history --drafts"
            ],
            "folders.md": [
                """'{"folder":"INBOX"}' | & $mail preview --account isolated-folder --config -""",
                """'{"folder":"Agents"}' | & $mail read --account isolated-folder --config - --raw --defer-ack | Out-Null""",
            ],
            "scenarios.md": [
                r'& $mail preview --account isolated-folder --config "$examples\requests\isolated-folder.json"',
                r"& $mail send --account send-only --draft .\draft.local.json",
            ],
        }
        for file, commands in cases.items():
            text = (GUIDE / file).read_text("utf-8")
            blocks = re.findall(r"^```powershell\n(.*?)^```", text, re.M | re.S)
            lines = "".join(blocks).splitlines()
            for cmd in commands:
                self.assertIn(cmd, lines)
            self.assertFalse(any("--confirm" in line for line in lines))

    def test_long_example_in_two_projects(self):
        text = (GUIDE / "safety.md").read_text("utf8")
        match = re.search(
            r"^'(\{.*\})' \| & \$mail search --account support --config - --long-period$",
            text,
            re.M,
        )
        self.assertIsNotNone(match)
        request = json.loads(match[1])
        self.assertEqual(
            request,
            {
                "folder": "Support",
                "since": "2024-01-01",
                "before": "2026-01-01",
                "from": "user@example.org",
            },
        )
        session = self.imap.return_value.__enter__.return_value
        session.login.return_value = ("OK", [b"ok"])
        session.select.return_value = ("OK", [b"1"])
        session.response.side_effect = lambda key: (key, [b"2"])
        session.uid.return_value = ("OK", [b""])
        for project in (self.first, self.second):
            os.chdir(project)
            args = ("search", "support", "--config", "-", "--long-period")
            first = self.call(*args, data=request)
            self.assertTrue(first["more"])
            second = self.call(*args, data=request | {"cursor": first["cursor"]})
            self.assertFalse(second["more"])
            self.assertEqual(first["interval"]["since"], second["interval"]["before"])
        self.assertEqual(session.uid.call_count, 4)
        self.assertTrue(all(c.args[0] == "search" for c in session.uid.call_args_list))
        self.smtp.assert_not_called()

    def test_correspondence_two_projects(self):
        text = (GUIDE / "safety.md").read_text("utf8")
        skill = (ROOT / "skills/agent-mail/SKILL.md").read_text("utf8")
        queries = re.findall(
            r"^'(\{.*\})' \| & \$mail search --account demo --config -$", text, re.M
        )
        self.assertEqual(len(queries), 2)
        for query in queries:
            self.assertIn(query, skill)
        incoming, outgoing = map(json.loads, queries)
        self.assertEqual(incoming["from"], outgoing["to"])
        self.assertEqual(incoming["folder"], "INBOX")
        self.assertEqual(outgoing["folder"], "Sent")
        self.assertNotIn("include_cc", outgoing)
        profile = json.loads((self.accounts / "support.json").read_bytes())
        demo = self.accounts / "demo.json"
        session = self.imap.return_value.__enter__.return_value
        session.login.return_value = ("OK", [b"ok"])
        session.select.return_value = ("OK", [b"1"])
        session.response.side_effect = lambda key: (key, [b"2"])
        target = incoming["from"]

        def reply(cmd, *args):
            if cmd == "search":
                self.assertEqual(len(args), 8)
                return "OK", [b"1"]
            self.assertEqual(cmd, "fetch")
            self.assertIn("BODY.PEEK[HEADER.FIELDS", args[1])
            self.assertNotIn("BCC", args[1])
            if " TO" in args[1]:
                head = "From: owner@example.org\r\nTo: " + direct
                if " CC" in args[1]:
                    head += "\r\nCc: " + target
            else:
                head = "From: " + target
            return "OK", [
                (b"1 (UID 1 FLAGS () RFC822.SIZE 500", (head + "\r\n\r\n").encode()),
                b")",
            ]

        session.uid.side_effect = reply
        for directory in (self.first, self.second):
            os.chdir(directory)
            profile["policy"]["allowed_read_folders"] = ["INBOX", "Sent"]
            demo.write_text(json.dumps(profile), encoding="utf-8")
            args = ("search", "demo", "--config", "-")
            self.assertEqual(len(self.call(*args, data=incoming)["messages"]), 1)
            session.select.assert_called_with('"INBOX"', readonly=True)
            direct = target
            rows = self.call(*args, data=outgoing)["messages"]
            self.assertEqual([r["matched_recipient"] for r in rows], ["to"])
            self.assertNotIn(target, str(rows))
            self.assertNotIn("body", rows[0])
            direct = "other@example.org"
            self.assertFalse(self.call(*args, data=outgoing)["messages"])
            session.select.assert_called_with('"Sent"', readonly=True)
            row = self.call(*args, data=outgoing | {"include_cc": True})["messages"][0]
            self.assertEqual(row["matched_recipient"], "cc")
            self.assertNotIn("other@example.org", str(row))
            self.assertNotIn("body", row)
            profile["policy"]["allowed_read_folders"] = ["INBOX"]
            demo.write_text(json.dumps(profile), encoding="utf-8")
            self.imap.reset_mock()
            self.secret.reset_mock()
            self.call(*args, data=outgoing, code=2)
            self.local_only()
