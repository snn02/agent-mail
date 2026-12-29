"""Verify the ZIP byte for byte, then run isolated offline upgrade tests."""

import argparse
import ast
import hashlib
import re
import shutil
import urllib.request
import json
import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


BASELINE = (
    "v1.14.0",
    "agent-mail-windows-x64.zip",
    "27552f3c179c3a5c9bd57b46916aef5ca0c5008493f01e53e324a47bb52ad907",
)

PRE_DRAFTS = (
    "v1.4.0",
    "agent-mail-windows-x64.zip",
    "bb1b407c38aa6b4ff4a7b26d0bf2947c93ecaef576ad83ffc33780241dc44b22",
)


def previous_release(directory, stable=None):
    require(BASELINE[0] == stable, "Outdated upgrade baseline")
    return pinned_release(directory, BASELINE)


def pinned_release(directory, spec):
    tag, filename, digest = spec
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag), "Invalid baseline version")
    path = directory / f"agent-mail-{tag}.zip"

    def verify_hash(candidate):
        require(
            hashlib.sha256(candidate.read_bytes()).hexdigest() == digest,
            "Unexpected baseline SHA-256",
        )

    if path.exists():
        verify_hash(path)
    else:
        url = f"https://github.com/snn02/agent-mail/releases/download/{tag}/{filename}"
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            download = Path(tmp) / "download.zip"
            with (
                urllib.request.urlopen(url, timeout=90) as response,
                download.open("wb") as out,
            ):
                shutil.copyfileobj(response, out)
            verify_hash(download)
            download.rename(path)
    return path, tag[1:]


def verify(package, runtime):
    expected = {
        "agent-mail.cmd": Path("tools/agent-mail.cmd").read_bytes(),
        **{
            name: Path(name).read_bytes()
            for name in (
                "README.md",
                "CLI.md",
                "install-skill.ps1",
                "examples/account.json",
                "examples/draft.json",
                "examples/draft-files.json",
                "docs/user-guide/README.md",
                "docs/user-guide/folders.md",
                "docs/user-guide/profiles.md",
                "docs/user-guide/scenarios.md",
                "docs/user-guide/safety.md",
                "examples/profiles/read-only.json",
                "examples/profiles/isolated-folder.json",
                "examples/profiles/reports.json",
                "examples/profiles/support.json",
                "examples/profiles/drafts-only.json",
                "examples/profiles/send-only.json",
                "examples/requests/read-only.json",
                "examples/requests/isolated-folder.json",
                "examples/requests/reports.json",
                "examples/requests/support.json",
                "examples/requests/drafts-only.json",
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
                "agent_mail/history.py",
                "agent_mail/drafts.py",
                "agent_mail/operations.py",
                "agent_mail/inbox.py",
                "agent_mail/settings.py",
                "agent_mail/attachments.py",
                "agent_mail/setup_folders.py",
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


def verify_docs(readme, members, tracked, script):
    prefix = "https://github.com/snn02/agent-mail/blob/main/"
    for link in re.findall(r"\]\(([^)]+)\)", readme):
        path = link.partition("#")[0]
        if path.startswith(prefix):
            require(path[len(prefix) :] in tracked, "Unknown repository link")
        elif path and not path.startswith("https://"):
            require(path in members, "Unknown package link")
    blocks = [
        b.strip() for b in re.findall(r"^```powershell\n(.*?)^```", readme, re.M | re.S)
    ]
    approved = re.findall(
        r"^# BEGIN EXAMPLE\n(.*?)\n# END EXAMPLE", script, re.M | re.S
    )
    require(
        len(approved) == 3 and all(b in blocks for b in approved),
        "Offline example changed",
    )
    for block in blocks:
        for line in block.splitlines():
            if line.strip().startswith("#"):
                continue
            if re.match(r"^\s*\$(?:dir|mail)\s*=", line, re.I):
                require(
                    line
                    in (
                        r'$dir = "$env:LOCALAPPDATA\agent-mail"',
                        r'$mail = "$dir\bin\agent-mail.cmd"',
                        r"$mail = Join-Path $env:LOCALAPPDATA 'agent-mail\bin\agent-mail.cmd'",
                    ),
                    "Unexpected client path",
                )
                continue
            require(
                not re.search(
                    r"""(?i)(?:^|[\s;&|'"\\/])agent-mail(?:\.cmd|\.exe)?(?=[\s;&|'"]|$)""",
                    line,
                ),
                "Untrusted command path",
            )


def check_examples(package, pwsh):
    script = Path("tools/test-examples.ps1").resolve()
    tracked = set(
        subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    )
    with ZipFile(package) as z:
        verify_docs(
            (z.read("README.md") + b"\n" + z.read("CLI.md"))
            .decode()
            .replace("\r\n", "\n"),
            set(z.namelist()),
            tracked,
            script.read_text(encoding="utf-8"),
        )
    with tempfile.TemporaryDirectory(prefix="Примеры почты ") as tmp:
        base = Path(tmp).resolve()
        local = base / "agent-mail-windows-x64.zip"
        shutil.copyfile(package, local)
        digest = hashlib.sha256(local.read_bytes()).hexdigest()
        (base / "SHA256SUMS.txt").write_text(
            f"{digest}  {local.name}\n", encoding="ascii"
        )
        result = subprocess.run(
            [pwsh, "-NoProfile", "-NonInteractive", "-File", str(script)],
            env=dict(os.environ, LOCALAPPDATA=str(base)),
            cwd=base,
            capture_output=True,
            timeout=60,
        )
        stages = {
            10: "isolation",
            11: "installation",
            12: "version/profile",
            13: "doctor",
            14: "preview",
            15: "state",
        }
        require(
            result.returncode == 0,
            "Offline example failure: " + stages.get(result.returncode, "PowerShell"),
        )
    print("ZIP links and offline PowerShell installation, doctor, preview passed")


def check_diagnostics(folder, base, env):
    code = r"""
from unittest.mock import patch
import sys, runpy
with patch("socket.create_connection", side_effect=AssertionError), patch("agent_mail.inbox.password_from_windows",return_value="synthetic"), patch("agent_mail.inbox.imaplib.IMAP4_SSL") as imap:
    server = imap.return_value.__enter__.return_value
    server.login.return_value = ("OK", [b"ok"])
    server.list.return_value = ("OK", [b'(\\Drafts) "/" "Drafts"'])
    server.select.return_value = ("OK", [b"0"])
    server.response.return_value = ("UIDVALIDITY", [b"321"])
    sys.argv.pop(0)
    runpy.run_path(sys.argv[0], run_name="__main__")
"""
    runtime = folder / "runtime"
    result = subprocess.run(
        [
            str(runtime / "python.exe"),
            "-I",
            "-B",
            "-c",
            code,
            str(runtime / "main.py"),
            "check",
            "--account",
            "drafts",
            "--drafts",
        ],
        cwd=base,
        env=env,
        capture_output=True,
        timeout=30,
    )
    require(
        result.returncode == 0
        and not result.stderr
        and json.loads(result.stdout)
        == {"connected": True, "draft_folder_verified": True, "append_checked": False},
        "Draft diagnostics changed",
    )


def exercise(base, package, previous, old_version, pwsh, unsupported):
    version = ast.literal_eval(
        Path("agent_mail/__init__.py").read_text().split("=", 1)[1].strip()
    )
    home = base / "agent-mail"
    profile = home / "accounts" / "test.json"
    profile.parent.mkdir(parents=True)
    expected_profile = Path("examples/account.json").read_bytes()
    profile.write_bytes(expected_profile)
    legacy = profile.with_name("legacy.json")
    legacy_bytes = json.dumps(
        {
            "account": "agent@example.com",
            "credential_target": "agent-example",
            "imap": {"server": "imap.example.com", "port": 993},
            "smtp": {"server": "smtp.example.com", "port": 465},
        }
    ).encode()
    legacy.write_bytes(legacy_bytes)
    archive_profile = profile.with_name("history.json")
    archive_data = json.loads(expected_profile)
    archive_data["policy"]["allow_history"] = True
    archive_bytes = json.dumps(archive_data).encode()
    archive_profile.write_bytes(archive_bytes)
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
        if expected == version:
            help_text = run(folder, "search", "--help")
            require(
                all(
                    option in help_text
                    for option in (
                        "--summary",
                        "--pages",
                        "--diagnostics",
                        "--long-period",
                        "--fast-from",
                        "--fast-to",
                        "include_cc",
                        "--resumable",
                        "--large-headers",
                    )
                ),
                "Missing search options",
            )
        else:
            rejected = subprocess.run(
                [
                    str(folder / "agent-mail.cmd"),
                    "search",
                    "--account",
                    "history",
                    "--summary",
                    "--config",
                    "-",
                ],
                input=b'{"to":"person@example.org"}',
                capture_output=True,
                timeout=30,
                cwd=base,
                env=env,
            )
            require(
                rejected.returncode == 2 and not rejected.stdout,
                "Old client accepted summary search",
            )
        draft = Path("examples/draft.json").read_bytes()
        reply = json.loads(
            run(folder, "send", "--account", "test", "--draft", "-", data=draft)
        )
        require(
            reply == {"sent": False, "from": "agent@example.com", **json.loads(draft)},
            "Invalid preview",
        )
        require(
            profile.read_bytes() == expected_profile,
            "Profile changed",
        )
        require(legacy.read_bytes() == legacy_bytes, "Legacy profile changed")
        for name, mode, raw, send in (
            ("test", "read-only", False, False),
            ("history", "read-only", False, False),
            ("legacy", "full", True, True),
        ):
            info = json.loads(run(folder, "doctor", "--account", name))
            require(
                info
                == {
                    "mode": mode,
                    "read": True,
                    "raw": raw,
                    "draft_local": True,
                    "send": send,
                    "server_checked": False,
                },
                "Profile permissions changed",
            )
            require(
                json.loads(run(folder, "doctor", "--account", name, "--history"))
                == {**info, "history": name == "history"},
                "History permissions changed",
            )
        require(
            archive_profile.read_bytes() == archive_bytes, "History profile changed"
        )
        for name in ("test", "history", "legacy"):
            info = json.loads(run(folder, "doctor", "--account", name))
            require(
                json.loads(run(folder, "doctor", "--account", name, "--drafts"))
                == {**info, "drafts": False},
                "Draft rights expanded",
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
    subprocess.run(
        [str(active / "runtime/python.exe"), "-I", "-B", "tools/package_suites.py"],
        env=dict(env, GUIDE_TEST_ROOT=str(active)),
        check=True,
        timeout=180,
    )

    def check_files():
        help_text = run(active, "send", "--help")
        require(
            "attachments" in help_text and "cc" in help_text.split(),
            "Missing send help",
        )
        example = json.loads((active / "examples/draft-files.json").read_bytes())
        names = ["Авансовый отчёт 17.xlsx", "Чеки/Чек за такси № 5.pdf"]
        require(example["attachments"] == names, "Unexpected example paths")
        require(
            example["cc"] == ["review@example.org", "archive@example.org"], "Wrong Cc"
        )
        for name in names:
            path = base / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic")
        preview = run(
            active,
            "send",
            "--account",
            "test",
            "--draft",
            "-",
            data=json.dumps(example, ensure_ascii=False).encode(),
        )
        require(
            json.loads(preview)
            == {
                **example,
                "sent": False,
                "from": "agent@example.com",
                "attachments": [Path(name).name for name in example["attachments"]],
            },
            "Unexpected preview with attachments",
        )

    check_files()
    drafts = home / "drafts.sqlite3"
    require(not db.exists() and not drafts.exists(), "Preview modified state")
    enabled = profile.with_name("drafts.json")
    archive_data["mode"] = "drafts"
    archive_data["policy"]["draft_folder"] = "Drafts"
    approved = json.dumps(archive_data).encode()
    enabled.write_bytes(approved)
    active.rename(home / "clean")
    install(unsupported)
    folder = active
    result = subprocess.run(
        [str(folder / "agent-mail.cmd"), "doctor", "--account", "drafts"],
        env=env,
        cwd=base,
        capture_output=True,
        timeout=30,
    )
    require(
        result.returncode == 2 and not result.stdout,
        "Old client accepted new permissions",
    )
    require(
        enabled.read_bytes() == approved and not drafts.exists(),
        "Unsupported client changed draft data",
    )
    active.rename(home / "unsupported")
    install(previous)
    subprocess.run(
        [
            str(active / "runtime/python.exe"),
            "-I",
            "-B",
            "-c",
            "from agent_mail.operations import reserve,account_scope,fingerprint; from agent_mail.settings import account; reserve('c'*32,account_scope(account('drafts'),'drafts'),fingerprint('test'),321)",
        ],
        cwd=base,
        env=env,
        check=True,
        timeout=30,
    )
    reserved = drafts.read_bytes()
    expected_profile = (active / "examples/account.json").read_bytes()
    profile.write_bytes(expected_profile)
    confirm(check(old_version))
    check_files()
    check_diagnostics(active, base, env)
    skill = base / ".agents/skills/agent-mail"
    source = active / "skills/agent-mail"
    expected_skill = {
        name: (source / name).read_bytes()
        for name in ("SKILL.md", "agents/openai.yaml")
    }
    subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(active / "install-skill.ps1"),
            "-UserRoot",
            str(base),
        ],
        cwd=base,
        env=env,
        capture_output=True,
        timeout=30,
        check=True,
    )

    def verify_skill():
        for name, data in expected_skill.items():
            require(
                (skill / name).read_bytes() == data,
                "Previously installed skill changed",
            )

    verify_skill()
    saved = db.read_bytes()
    active.rename(backup)
    install(package)
    download = profile.with_name("download.json")
    download_data = json.loads(archive_bytes)
    download_data["policy"]["allow_attachments"] = True
    download_bytes = json.dumps(download_data).encode()
    download.write_bytes(download_bytes)
    large = profile.with_name("large.json")
    large_data = json.loads(archive_bytes)
    large_data["policy"]["allow_large_headers"] = True
    large_bytes = json.dumps(large_data).encode()
    large.write_bytes(large_bytes)
    disabled = profile.with_name("disabled.json")
    disabled_bytes = json.dumps(
        large_data | {"policy": large_data["policy"] | {"allow_large_headers": False}}
    ).encode()
    disabled.write_bytes(disabled_bytes)
    for expected in (version, old_version):
        folder = check(expected)
        for account_name in ("large", "disabled"):
            probe = json.loads(
                run(folder, "doctor", "--account", account_name, "--history")
            )
            require(probe["history"] is True, "History unavailable")
        require(
            disabled.read_bytes() == disabled_bytes,
            "Disabled large message policy changed",
        )
        require(large.read_bytes() == large_bytes, "Large message policy changed")
        for profile_name, allowed, raw in (
            ("download", True, False),
            ("history", False, False),
            ("legacy", False, True),
        ):
            info = json.loads(
                run(folder, "doctor", "--account", profile_name, "--attachments")
            )
            require(
                info["attachments"] is allowed
                and info["raw"] is raw
                and ("warning" in info) == raw,
                "Unexpected download rights",
            )
        require(download.read_bytes() == download_bytes, "Download profile changed")
        check_files()
        check_diagnostics(folder, base, env)
        verify_skill()
        require(
            enabled.read_bytes() == approved and drafts.read_bytes() == reserved,
            "Draft profile or journal changed",
        )
        rights = json.loads(run(folder, "doctor", "--account", "drafts", "--drafts"))
        require(rights["drafts"] and not rights["send"], "Wrong draft permissions")
        status = json.loads(
            run(
                folder,
                "draft",
                "status",
                "--account",
                "drafts",
                "--input",
                "-",
                data=json.dumps({"key": "c" * 32}).encode(),
            )
        )
        require(status == {"state": "unknown"}, "Lost draft reservation")
        require(db.read_bytes() == saved, "State changed during upgrade")
        confirm(folder)
        require(db.read_bytes() == saved, "Duplicate receipt changed journal")
        require(
            profile.read_bytes() == expected_profile,
            "Profile changed",
        )
        if backup.exists():
            active.rename(home / "candidate")
            backup.rename(active)
    verify_skill()
    require(legacy.read_bytes() == legacy_bytes, "Legacy profile changed")
    require(
        enabled.read_bytes() == approved and drafts.read_bytes() == reserved,
        "Rollback changed draft data",
    )
    print(
        f"Clean install, preview, update {old_version} -> {version}, rollback, previous skill and state passed"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("package")
    parser.add_argument("runtime")
    parser.add_argument("--stable", required=True)
    parser.add_argument("--pwsh", required=True)
    args = parser.parse_args()
    verify(args.package, args.runtime)
    check_examples(args.package, args.pwsh)
    previous, old_version = previous_release(Path("build"), args.stable)
    with tempfile.TemporaryDirectory(prefix="Проверка почты ") as temp:
        unsupported, _ = pinned_release(Path("build"), PRE_DRAFTS)
        exercise(
            Path(temp), args.package, previous, old_version, args.pwsh, unsupported
        )
