"""Synthetic IMAP transport for a child process. No real credentials or network."""

import base64
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

root = Path(sys.argv.pop(1)).resolve()
mode = sys.argv.pop(1)
sys.path.insert(0, str(root))
import agent_mail  # noqa: E402

assert Path(agent_mail.__file__).resolve().parents[1] == root
target = "targetmarker@example.org"
uids = {"mixed": [35, 34, 33, 3, 2, 1], "lost": [33, 1], "empty": []}.get(mode, [1])


verified_fetches = []


class Fake:
    def login(self, *args):
        return "OK", [b"ok"]

    def select(self, name, readonly):
        assert name == '"foldermarker"' and readonly
        return "OK", [b"1"]

    def response(self, key):
        return key, [
            str(max(uids, default=0) + 1 if key == "UIDNEXT" else 321).encode()
        ]

    def uid(self, command, *args):
        if command == "search":
            if mode == "error":
                return "NO", [b"servererrormarker"]
            lo, hi = map(int, args[2].split(":"))
            return "OK", [" ".join(str(i) for i in uids if lo <= i <= hi).encode()]
        assert command == "fetch"
        uid = int(args[0])
        section = (
            "HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO TO"
            + (" CC" if mode == "mixed" else "")
            + ")"
        )
        assert args[1] == f"(UID FLAGS RFC822.SIZE BODY.PEEK[{section}]<0.16385>)"
        verified_fetches.append(uid)
        if mode == "lost" and uid == 1:
            raise OSError("disconnectmarker")
        to = target
        if mode == "mixed" and uid in (35, 34, 33):
            repeat = "othermarker@example.org" if uid == 33 else target
            text = {
                35: f"({repeat}) Иван",
                34: f"Иван ({repeat}) группа",
                33: f"Иван ({repeat})",
            }[uid]
            b64 = base64.b64encode(text.encode()).decode()
            to = f'"=?utf-8?B?{b64}?=" <{target}>'
        if uid == 2:
            to = "differentmarker@example.org"
        cc = f"Cc: {target}\r\n" if mode == "mixed" and uid == 1 else ""
        raw = (
            f"From: sendermarker@example.org\r\nSubject: filtermarker subjectmarker\r\nTo: {to}\r\n"
            f"{cc}Message-ID: <idmarker@example.org>\r\n\r\n"
        ).encode()
        size = 3000000 if uid == 3 else len(raw)
        meta = f"1 (UID {uid} FLAGS () RFC822.SIZE {size} BODY[{section}]<0> {{{len(raw)}}}"
        return "OK", [(meta.encode(), raw), b")"]

    def logout(self):
        return "BYE", [b"bye"]

    def shutdown(self):
        pass


with (
    patch("socket.socket.connect", side_effect=AssertionError),
    patch(
        "agent_mail.inbox.password_from_windows", return_value="secretmarker"
    ) as secret,
    patch("agent_mail.inbox.imaplib.IMAP4_SSL", return_value=Fake()) as transport,
):
    try:
        runpy.run_path(str(root / "main.py"), run_name="__main__")
    finally:
        expected = 0 if mode == "denied" else 2 if mode in ("mixed", "lost") else 1
        assert transport.call_count == secret.call_count == expected
        # A partial result alone does not prove that the simulated break was reached.
        assert verified_fetches == (uids if mode not in ("denied", "error") else [])
