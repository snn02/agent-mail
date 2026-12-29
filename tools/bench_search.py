"""Synthetic IMAP benchmark. Run with a trusted source tree or extracted runtime."""

from contextlib import contextmanager, redirect_stdout, redirect_stderr
from datetime import date, timedelta
from pathlib import Path
import io
import importlib.util
import hashlib
import json
import sys
import time
from unittest.mock import patch

SIZE = 100_000
RARE = set(range(5000, 100001, 5000))
TARGET = "user@example.org"
EARLY, BOUNDARY, END = "2024-01-01", "2024-12-31", "2026-01-01"


def require(ok):
    if not ok:
        raise RuntimeError("Unexpected benchmark result")


def delivered(uid):
    return date(2024, 1, 1) + timedelta(days=(uid - 1) * 730 // (SIZE - 1))


class Server:
    def __init__(self, recipient):
        self.recipient = recipient
        self.commands = self.headers = self.calls = self.connections = self.volume = 0
        self.skips = 0
        self.disconnected = False

    @contextmanager
    def connect(self, profile):
        self.connections += 1
        yield self

    def select(self, name, readonly):
        require(readonly and name == '"Support"')
        self.commands += 1
        return "OK", [b"100000"]

    def response(self, key):
        return key, [{"UIDVALIDITY": b"42", "UIDNEXT": b"100001"}[key]]

    def uid(self, cmd, *args):
        self.commands += 1
        if cmd == "search":
            require(
                args[:2] == (None, "UID")
                and args[3:5] == ("UNDELETED", "SINCE")
                and args[6] == "BEFORE"
            )
            lo, hi = map(int, args[2].split(":"))
            dates = {"01-Jan-2024": EARLY, "31-Dec-2024": BOUNDARY, "01-Jan-2026": END}
            start, end = dates[args[5]], dates[args[7]]
            field = "TO" if self.recipient else "FROM"
            require(args[8:] in ((), (field, '"user@example.org"')))
            found = [
                str(i)
                for i in range(lo, hi + 1)
                if start <= str(delivered(i)) < end
                and (not args[8:] or i in RARE or i in (1, 2, 3))
            ]
            raw = " ".join(found).encode()
            self.volume += len(raw)
            return "OK", [raw]
        require(
            cmd == "fetch"
            and args[1]
            == "(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO"
            + (" TO" if self.recipient else "")
            + ")]<0.16385>)"
        )
        self.headers += 1
        uid = int(args[0])
        if self.simulate_loss and uid == 95000 and not self.disconnected:
            self.disconnected = True
            raise OSError("synthetic disconnect")
        sender = {1: "Group: user@example.org;", 2: TARGET, 3: TARGET}.get(
            uid, TARGET if uid in RARE else "other@example.org"
        )
        size = 3000000 if uid == 2 else (17000 if uid == 3 else 500)
        subject = "x" * 16500 if uid == 3 else "Report"
        if self.recipient:
            sender = (
                "owner@example.org\r\nTo: " + sender + ", hidden-test-value@example.org"
            )
        raw = f"From: {sender}\r\nSubject: {subject}\r\n\r\n".encode()[:16385]
        self.volume += len(raw)
        return "OK", [(f"1 (UID {uid} FLAGS () RFC822.SIZE {size}".encode(), raw), b")"]


def run(cli, mode, recipient=False):
    server = Server(recipient)
    server.simulate_loss = mode == "interrupt"
    profile = cli.settings.validate_account(
        {
            "account": "agent@example.org",
            "credential_target": "agent-example-support",
            "mode": "read-only",
            "imap": {"server": "imap.example.org", "port": 993},
            "policy": {"allow_history": True, "allowed_read_folders": ["Support"]}
            | ({"allow_large_headers": True} if mode == "large" else {}),
        },
        "imap",
    )
    options = (
        []
        if mode == "full"
        else [
            "--fast-to" if recipient else "--fast-from",
            "--long-period",
            "--resumable",
        ]
    )
    if mode == "large":
        options.append("--large-headers")
    rows = []
    start = time.perf_counter()
    with (
        patch.object(cli.cli, "account", lambda *_: profile),
        patch.object(cli.history, "mailbox", server.connect),
        patch("socket.create_connection", side_effect=AssertionError),
    ):
        for since, before in (
            [(BOUNDARY, END), (EARLY, BOUNDARY)] if mode == "full" else [(EARLY, END)]
        ):
            request = {
                "folder": "Support",
                "to" if recipient else "from": TARGET,
                "since": since,
                "before": before,
                "limit": 32,
            }
            while True:
                server.calls += 1
                require(server.calls <= 7000)
                data = io.TextIOWrapper(io.BytesIO(json.dumps(request).encode()))
                stream = io.StringIO()
                error = io.StringIO()
                with (
                    patch("sys.stdin", data),
                    redirect_stdout(stream),
                    redirect_stderr(error),
                ):
                    code = cli.cli.main(
                        ["search", "--account", "support", "--config", "-", *options]
                    )
                require(code in (0, 6))
                combined = stream.getvalue() + error.getvalue()
                require("hidden-test-value" not in combined)
                if recipient:
                    require(
                        TARGET not in combined and "other@example.org" not in combined
                    )
                page = json.loads(stream.getvalue())
                if recipient:
                    require(
                        all(
                            row["matched_recipient"] == "to" for row in page["messages"]
                        )
                    )
                require(bool(page["errors"]) == (code == 6))
                server.skips += len(page["errors"])
                rows.extend(page["messages"])
                if not page["more"]:
                    break
                request["cursor"] = page["cursor"]
    expected = sorted(RARE, reverse=True) + ([2] if mode == "large" else [])
    require([int(r["id"].split(".")[3]) for r in rows] == expected)
    require(server.disconnected == server.simulate_loss)
    require(
        server.skips == ({"large": 1, "interrupt": 3}.get(mode, 2)) + int(recipient)
    )
    require(
        [r["headers_only"] for r in rows if "headers_only" in r]
        == ([True] if mode == "large" else [])
    )
    print(
        json.dumps(
            {
                "mode": mode,
                "version": cli.VERSION,
                "seconds": round(time.perf_counter() - start, 3),
                **vars(server),
                "matches": len(rows),
                "rows_sha256": hashlib.sha256(
                    json.dumps(rows, sort_keys=True).encode()
                ).hexdigest(),
            }
        )
    )
    return rows, server.commands


if __name__ == "__main__":
    require(len(sys.argv) == 2 or sys.argv[2:] == ["--recipient"])
    recipient = len(sys.argv) == 3
    # Load only the requested package. A Windows runtime also contains
    # native extensions for its own interpreter, not necessarily ours.
    init = (Path(sys.argv[1]) / "agent_mail" / "__init__.py").resolve(strict=True)
    spec = importlib.util.spec_from_file_location("agent_mail", init)
    package = importlib.util.module_from_spec(spec)
    sys.modules["agent_mail"] = package
    spec.loader.exec_module(package)
    import agent_mail.cli
    import agent_mail.settings

    require(Path(agent_mail.__file__).resolve() == init)
    control, total = run(agent_mail, "full", recipient)
    if agent_mail.VERSION != "1.12.0":
        fast, used = run(agent_mail, "fast", recipient)
        require(control == fast and total >= used * 10)
        run(agent_mail, "large", recipient)
        recovered, _ = run(agent_mail, "interrupt", recipient)
        require(control == recovered)
