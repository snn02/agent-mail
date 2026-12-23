"""Client-side IMAP framing and CLI streams, without sockets or real data."""

import io
import unittest
import test_check_drafts
import test_protocol
from agent_mail.operations import reserve, account_scope, fingerprint
from agent_mail.settings import home
from agent_mail.drafts import message_id


class FolderWire(test_protocol.Wire):
    def __init__(self, mode, folder, mid=None):
        self.target = b'"' + folder.encode() + b'"'
        self.mid = mid
        super().__init__(mode)

    def send(self, data):
        tag, cmd = data.rstrip().split(b" ", 1)
        if cmd == b'LIST "" ' + self.target:
            payload = b'* LIST (\\Drafts) "/" ' + self.target + b"\r\n"
            if self.mode == "duplicate":
                payload *= 2
            elif self.mode == "repeated_role":
                payload = payload.replace(b"\\Drafts", b"\\Drafts \\Drafts")
            elif self.mode == "two_roles":
                payload = payload.replace(b"\\Drafts", b"\\Drafts \\Sent")
            elif self.mode == "missing":
                payload = payload.replace(b"\\Drafts", b"")
            elif self.mode == "other":
                payload = payload.replace(self.target, b'"private"')
            elif self.mode == "lost":
                self.calls.append(b"LIST")
                self.stream = io.BytesIO(b"")
                return
            elif self.mode == "bad":
                self.calls.append(b"LIST")
                self.stream = io.BytesIO(tag + b" BAD private\r\n")
                return
        elif cmd == b"EXAMINE " + self.target:
            if self.mode == "denied":
                self.calls.append(b"EXAMINE")
                self.stream = io.BytesIO(tag + b" NO private\r\n")
                return
            payload = b"* 1 EXISTS\r\n* OK [UIDVALIDITY 321] v\r\n"
            if self.mode == "changed":
                payload = payload.replace(b"321", b"322")
            elif self.mode == "invalid":
                payload = payload.replace(b"321", b"0")
        elif (
            self.mid
            and cmd
            == b'UID SEARCH UNDELETED DRAFT HEADER Message-ID "' + self.mid + b'"'
        ):
            hits = {"none": b"", "many": b"9 10"}.get(self.mode, b"9")
            payload = b"* SEARCH " + hits + b"\r\n"
        elif (
            self.mid
            and cmd
            == b"UID FETCH 9 (UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]<0.1025>)"
        ):
            flags = {"removed": b"\\Seen", "deleted": b"\\Draft \\Deleted"}.get(
                self.mode, b"\\Draft"
            )
            literal = b"Message-ID: " + self.mid + b"\r\n\r\n"
            payload = (
                b"* 1 FETCH (FLAGS (%s) RFC822.SIZE 500 BODY[HEADER.FIELDS (MESSAGE-ID)]<0> {%d}\r\n"
                % (flags, len(literal))
                + literal
                + b" UID 9)\r\n"
            )
        elif cmd == b"CAPABILITY" or cmd.startswith(b"LOGIN ") or cmd == b"LOGOUT":
            return super().send(data)
        else:
            self.calls.append(b"UNEXPECTED")
            raise AssertionError
        self.calls.append(cmd.split()[1] if cmd.startswith(b"UID ") else cmd.split()[0])
        self.stream = io.BytesIO(payload + tag + b" OK private\r\n")


class CheckWireTest(unittest.TestCase):
    setUp = test_check_drafts.CheckDrafts.setUp
    use_profile = test_check_drafts.CheckDrafts.use_profile
    enabled = test_check_drafts.CheckDrafts.enabled
    probe = test_check_drafts.CheckDrafts.probe
    call = test_check_drafts.CheckDrafts.call

    def wire(self, mode, folder="Drafts", mid=None):
        client = FolderWire(mode, folder, mid)
        self.imap.side_effect = [client]
        return client

    def assert_session(self, client, expected):
        # The embedded imaplib also refreshes capabilities immediately after LOGIN.
        refreshed = expected[:2] + [b"CAPABILITY"] + expected[2:]
        self.assertIn(client.calls, (expected, refreshed))

    def test_check_protocol(self):
        for mode, code, reason in (
            ("ok", 0, None),
            ("duplicate", 4, "unverified"),
            ("repeated_role", 4, "unverified"),
            ("missing", 4, "unverified"),
            ("other", 4, "unverified"),
            ("two_roles", 4, "unverified"),
            ("invalid", 4, "uidvalidity"),
            ("denied", 4, "unavailable"),
            ("bad", 4, "protocol"),
            ("lost", 4, "connection"),
        ):
            with self.subTest(mode=mode):
                name = "Mail/&BCI-" if mode == "ok" else "Drafts"
                self.enabled(name)
                client = self.wire(mode, name)
                self.probe(code, reason)
                calls = [b"CAPABILITY", b"LOGIN", b"LIST"]
                if mode in ("ok", "denied", "invalid"):
                    calls.append(b"EXAMINE")
                self.assert_session(client, calls + [b"LOGOUT"])
        self.assertFalse(list(home().glob("*.sqlite3*")))

    def test_status_checks_own_header_only(self):
        profile = self.enabled()
        key = "b" * 32
        item, _ = reserve(key, account_scope(profile, "test"), fingerprint("test"), 321)
        mid = message_id(profile, item.nonce).encode()
        journal = home() / "drafts.sqlite3"
        saved = journal.read_bytes()
        for mode in ("ok", "none", "many", "removed", "deleted", "changed"):
            with self.subTest(mode=mode):
                client = self.wire(mode, mid=mid)
                result = self.call(
                    "draft", "status", "--input", "-", "--check", data={"key": key}
                )
                self.assertEqual(
                    result,
                    {
                        "state": "unknown",
                        "observation": "match" if mode == "ok" else "unverified",
                    },
                )
                calls = [b"CAPABILITY", b"LOGIN", b"LIST", b"EXAMINE"]
                if mode != "changed":
                    calls.append(b"SEARCH")
                    if mode not in ("none", "many"):
                        calls.append(b"FETCH")
                self.assert_session(client, calls + [b"LOGOUT"])
                self.assertEqual(saved, journal.read_bytes())
        self.smtp.assert_not_called()

    def test_external_streams(self):
        import json
        import subprocess
        import sys
        from pathlib import Path
        import agent_mail

        self.enabled()
        package = Path(agent_mail.__file__).resolve().parents[1]
        tests = Path(__file__).resolve().parent
        program = """import sys,runpy
from unittest.mock import patch
sys.path[:0]=sys.argv[1:3]
from test_check_wire import FolderWire
wire=FolderWire(sys.argv[3],"Drafts")
sys.argv=[sys.argv[4],"check","--drafts","--account","test"]
with patch("socket.create_connection",side_effect=AssertionError),patch("agent_mail.inbox.password_from_windows",return_value="private"),patch("agent_mail.inbox.imaplib.IMAP4_SSL",return_value=wire):
    runpy.run_path(sys.argv[0],run_name="__main__")
"""
        for mode, code in (("ok", 0), ("repeated_role", 4)):
            p = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    program,
                    package,
                    tests,
                    mode,
                    package / "main.py",
                ],
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(p.returncode, code)
            self.assertFalse(p.stdout if code else p.stderr)
            raw = p.stderr if code else p.stdout
            self.assertNotIn(b"private", raw)
            self.assertNotIn(b"example.org", raw)
            result = json.loads(raw)
            if code:
                self.assertEqual(result["reason"], "unverified")
            else:
                self.assertEqual(
                    result,
                    {
                        "connected": True,
                        "draft_folder_verified": True,
                        "append_checked": False,
                    },
                )
