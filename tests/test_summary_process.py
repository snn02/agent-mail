"""Black-box output checks with a synthetic mailbox in an isolated CLI process."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import agent_mail


class SummaryProcess(unittest.TestCase):
    def invoke(self, case, code, *, copies=False):
        root = Path(agent_mail.__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "agent-mail/accounts/profilemarker.json"
            profile.parent.mkdir(parents=True)
            data = json.dumps(
                {
                    "account": "accountmarker@example.org",
                    "credential_target": "credentialmarker",
                    "imap": {"server": "servermarker.example.org", "port": 993},
                    "policy": {
                        "allow_history": True,
                        "allowed_read_folders": ["foldermarker"],
                    },
                }
            ).encode()
            profile.write_bytes(data)
            request = {
                "folder": "foldermarker",
                "subject": "filtermarker",
                "to": "targetmarker@example.org",
                "include_cc": copies,
            }
            if case == "denied":
                request["folder"] = "deniedmarker"
            child = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(Path(__file__).with_name("summary_child.py")),
                    str(root),
                    case,
                    "search",
                    "--account",
                    "profilemarker",
                    "--config",
                    "-",
                    "--summary",
                    "--pages",
                    "2",
                ],
                input=json.dumps(request).encode(),
                cwd=tmp,
                env=dict(os.environ, LOCALAPPDATA=tmp),
                capture_output=True,
                timeout=20,
            )
            # Never include untrusted streams in assertion failures.
            self.assertTrue(child.returncode == code, "unexpected CLI status")
            streams = child.stdout + child.stderr
            self.assertFalse(
                any(
                    value in streams.lower()
                    for value in (
                        b"marker",
                        b"example.org",
                        b"m1.",
                        b"c1.",
                        b"c2.",
                        tmp.encode().lower(),
                    )
                )
            )
            self.assertTrue(profile.read_bytes() == data)
            self.assertEqual(
                [p for p in Path(tmp).rglob("*") if p.is_file()], [profile]
            )
            if code:
                err = json.loads(child.stderr)
                self.assertTrue(
                    set(err) == {"error", "code"}
                    and err["code"] == code
                    and type(err["code"]) is int
                    and err["error"]
                    == {
                        2: "Папка запрещена профилем.",
                        4: "Ошибка IMAP. Проверьте папку и доступ к ней.",
                        6: "Неполная сводка. Проверьте stop и reasons.",
                    }[code]
                )
            else:
                self.assertFalse(child.stderr)
            if code not in (0, 6):
                self.assertFalse(child.stdout)
                return
            answer = json.loads(child.stdout)
            self.assertTrue(type(answer["server_filter"]) is bool)
            values = [answer[k] for k in ("pages", "matched", "different", "skipped")]
            values.extend(answer["reasons"].values())
            self.assertTrue(all(type(value) is int and value >= 0 for value in values))
            return answer

    def test_complete_and_empty(self):
        for case, count in [("ok", 1), ("empty", 0)]:
            answer = self.invoke(case, 0)
            self.assertTrue(
                answer
                == dict(
                    pages=1,
                    matched=count,
                    different=0,
                    skipped=0,
                    reasons={},
                    stop="end",
                    server_filter=False,
                )
            )

    def test_no_output_on_rejection(self):
        self.invoke("denied", 2)
        self.invoke("error", 4)

    def test_partial_and_failed(self):
        answer = self.invoke("mixed", 6, copies=True)
        self.assertTrue(
            answer
            == dict(
                pages=2,
                matched=3,
                different=1,
                skipped=2,
                reasons={"message_too_large": 1, "invalid_recipient": 1},
                stop="end",
                server_filter=False,
            )
        )
        answer = self.invoke("lost", 6)
        self.assertTrue(
            answer
            == dict(
                pages=1,
                matched=1,
                different=0,
                skipped=0,
                reasons={},
                stop="failure",
                server_filter=False,
            )
        )
