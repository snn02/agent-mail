"""Verify the ZIP byte for byte, then run isolated offline upgrade tests."""

import ast
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def verify(package, runtime):
    expected = {
        "agent-mail.cmd": Path("tools/agent-mail.cmd").read_bytes(),
        **{
            name: Path(name).read_bytes()
            for name in (
                "README.md",
                "install-skill.ps1",
                "examples/account.json",
                "examples/draft.json",
                "examples/read.json",
                "skills/agent-mail/SKILL.md",
                "skills/agent-mail/agents/openai.yaml",
            )
        },
        **{
            "runtime/" + name: Path(name).read_bytes()
            for name in (
                "main.py",
                "agent_mail/__init__.py",
                "agent_mail/cli.py",
                "agent_mail/credentials.py",
                "agent_mail/delivery.py",
                "agent_mail/inbox.py",
                "agent_mail/settings.py",
            )
        },
    }
    with ZipFile(runtime) as embedded:
        for name in embedded.namelist():
            expected["runtime/" + name] = embedded.read(name)
    with ZipFile(package) as archive:
        require(
            sorted(archive.namelist()) == sorted(expected), "Unexpected ZIP manifest"
        )
        for name, data in expected.items():
            require(archive.read(name) == data, "Unexpected ZIP content")
    print(f"ZIP verified: {len(expected)} files")


def exercise(base, package, previous):
    version = ast.literal_eval(
        Path("agent_mail/__init__.py").read_text().split("=", 1)[1].strip()
    )
    home = base / "agent-mail"
    profile = home / "accounts" / "test.json"
    profile.parent.mkdir(parents=True)
    profile.write_bytes(Path("examples/account.json").read_bytes())
    db = home / "receipts.sqlite3"
    env = dict(os.environ, LOCALAPPDATA=str(base))
    token = "b" * 64

    def run(folder, *args, data=b""):
        result = subprocess.run(
            [str(folder / "agent-mail.cmd"), *args],
            input=data,
            capture_output=True,
            timeout=30,
            cwd=base,
            env=env,
        )
        require(result.returncode == 0 and not result.stderr, "CLI failed")
        return result.stdout.decode("utf-8").strip()

    def check(expected):
        folder = home / "bin"
        require(run(folder, "--version") == "agent-mail " + expected, "Wrong version")
        require("send" in run(folder, "--help"), "Invalid help")
        draft = Path("examples/draft.json").read_bytes()
        reply = json.loads(
            run(folder, "send", "--account", "test", "--draft", "-", data=draft)
        )
        require(
            reply == {"sent": False, "from": "agent@example.com", **json.loads(draft)},
            "Invalid preview",
        )
        require(
            profile.read_bytes() == Path("examples/account.json").read_bytes(),
            "Profile changed",
        )
        return folder

    def confirm(folder):
        ack = run(
            folder,
            "ack",
            "--input",
            "-",
            data=json.dumps({"receipts": [token]}).encode(),
        )
        require(json.loads(ack) == {"acknowledged": 1}, "Invalid acknowledgement")
        connection = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        try:
            require(
                connection.execute("SELECT token FROM received").fetchall()
                == [(token,)],
                "Journal changed",
            )
        finally:
            connection.close()

    def install(archive):
        with ZipFile(archive) as source:
            source.extractall(home / "bin")

    active = home / "bin"
    backup = home / "backup"
    install(package)
    check(version)
    require(not db.exists(), "Preview modified state")
    active.rename(home / "clean")
    install(previous)
    confirm(check("1.1.0"))
    saved = db.read_bytes()
    active.rename(backup)
    install(package)
    for expected in (version, "1.1.0"):
        folder = check(expected)
        require(db.read_bytes() == saved, "State changed during upgrade")
        confirm(folder)
        require(db.read_bytes() == saved, "Duplicate receipt changed journal")
        require(
            profile.read_bytes() == Path("examples/account.json").read_bytes(),
            "Profile changed",
        )
        if backup.exists():
            active.rename(home / "candidate")
            backup.rename(active)
    print(
        f"Clean install, preview, update 1.1.0 -> {version}, rollback and state passed"
    )


if __name__ == "__main__":
    package, runtime, previous = sys.argv[1:]
    verify(package, runtime)
    with tempfile.TemporaryDirectory(prefix="Проверка почты ") as temp:
        exercise(Path(temp), package, previous)
