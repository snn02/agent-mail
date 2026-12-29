"""Owner-run Windows pilot. Never invoked by the CLI or by automated tests."""

import hashlib
from datetime import date, timedelta
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from zipfile import ZipFile

SOURCE = "AgentMailTest"
TARGET = "Drafts"
BODY = "Проверка связи ответа. Не отправлять."


def require(ok):
    if not ok:
        raise ValueError


def unique(pairs):
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def profile(source):
    user = json.loads(source.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    # This isolated pilot is intended for a legacy work profile. Never drop
    # a restrictive mode or policy when constructing a temporary profile.
    require(
        set(user)
        in (
            {"account", "credential_target", "imap"},
            {"account", "credential_target", "imap", "smtp"},
        )
    )
    return {k: user[k] for k in ("account", "credential_target", "imap")} | {
        "mode": "drafts",
        "policy": {
            "allow_history": True,
            "allow_raw_messages": False,
            "allowed_read_folders": [SOURCE],
            "draft_folder": TARGET,
            "max_message_bytes": 131072,
            "limit": 2,
        },
    }


def invoke(runtime, root, *args, data=None):
    cmd = [runtime / "python.exe", "-I", "-B", runtime / "main.py", *args]
    if args != ("--version",):
        cmd.extend(["--account", "pilot"])
    result = subprocess.run(
        cmd,
        cwd=root,
        env=dict(os.environ, LOCALAPPDATA=str(root)),
        input=json.dumps(data).encode(),
        timeout=150,
        capture_output=True,
    )
    require(not result.returncode and not result.stderr)
    if args == ("--version",):
        require(result.stdout.strip() == b"agent-mail 1.15.0")
        return
    return json.loads(result.stdout, object_pairs_hook=unique)


def exercise(call, address, marker):
    call("--version")
    flags = call("doctor", "--history", "--drafts")
    require(
        flags["mode"] == "drafts"
        and flags["history"]
        and flags["drafts"]
        and not flags["send"]
        and not flags["raw"]
        and not flags["server_checked"]
    )
    subject = "Agent mail test " + secrets.token_hex(10)
    print(
        "В почтовой программе отправьте себе одно обычное текстовое письмо без вложений."
    )
    print("Тема:", subject)
    print("Текст: Проверка черновика.")
    print("Поместите письмо в AgentMailTest. Допустимы только тестовые письма.")
    print("Поиск проверит заголовки писем за сегодня. Для отмены нажмите Enter.")
    if input("Разрешить поиск этого письма? Введите FIND: ") != "FIND":
        return
    today = date.today()
    found = call(
        "search",
        "--diagnostics",
        "--config",
        "-",
        data={
            "folder": SOURCE,
            "subject": subject,
            "from": address,
            "limit": 2,
            "since": str(today),
            "before": str(today + timedelta(days=1)),
        },
    )
    counts = found["diagnostics"]
    require(counts["missing_from"] == 0 and counts["invalid_from"] == 0)
    require(not found["more"] and not found["errors"] and len(found["messages"]) == 1)
    original = found["messages"][0]
    require(
        original["folder"] == SOURCE
        and original["subject"] == subject
        and original["from"] == address
    )
    data = {
        "key": secrets.token_hex(16),
        "id": original["id"],
        "to": address,
        "subject": "Re: " + subject,
        "body": BODY,
    }
    print("Найдено одно письмо с точной темой от вашего адреса.")
    if (
        input(
            "Разрешить чтение этого тестового письма для просмотра ответа? Введите VIEW: "
        )
        != "VIEW"
    ):
        return
    view = call("draft", "preview", "--input", "-", data=data)
    require(
        not view["saved"]
        and view["from"] == address
        and view["folder"] == TARGET
        and all(view[k] == v for k, v in data.items())
        and view["source"] == {"folder": SOURCE, "from": address, "subject": subject}
    )
    print("Исходное письмо:", SOURCE, subject)
    print("От кого и кому:", address)
    print("Папка:", TARGET)
    print("Тема ответа:", data["subject"])
    print("Текст:", BODY)
    print("Черновик может синхронизироваться с другими устройствами.")
    if input("Сохранить один ответ без отправки? Введите SAVE: ") != "SAVE":
        return
    data["confirmation"] = view["confirmation"]
    with marker.open("x", encoding="ascii") as f:
        f.write(data["key"])
    result = call("draft", "create", "--input", "-", "--confirm", data=data)
    require(result == {"state": "saved", "key": data["key"], "saved": True})
    print("Сервер принял запись. Повторно не сохраняйте.")
    if (
        input("Сверить заголовки этого ответа и оригинала? Введите VERIFY: ")
        == "VERIFY"
    ):
        link = call("draft", "verify", "--input", "-", data=data)
        require(
            link["state"] == "saved"
            and link["link"] in ("match", "mismatch", "unverified")
        )
        print("Результат сверки:", link["link"])
    print(
        "Проверьте в почтовой программе один черновик, его текст и связь с оригиналом. Не отправляйте."
    )


def run(archive, expected, local):
    require(local.is_absolute() and local.is_dir())
    home = local / "agent-mail"
    root = local / "agent-mail-pilot-v170"
    source = home / "accounts" / "work.json"
    files = (source, home / "receipts.sqlite3", home / "drafts.sqlite3")

    def snapshot():
        return [
            hashlib.sha256(path.read_bytes()).digest() if path.exists() else None
            for path in files
        ]

    payload = archive.read_bytes()
    require(hashlib.sha256(payload).hexdigest() == expected)
    before = snapshot()
    settings = profile(source)
    root.mkdir(exist_ok=True)
    require(
        root.resolve() == local.resolve() / root.name
        and root.resolve() != home.resolve()
    )
    marker = root / "attempt.txt"
    require(not marker.exists())
    # Only the journal and the operation key may remain after the pilot.
    client = root / "agent-mail"
    client.mkdir(exist_ok=True)
    require(
        client.resolve() == root.resolve() / client.name and not any(client.iterdir())
    )
    accounts = client / "accounts"
    accounts.mkdir()
    target = accounts / "pilot.json"
    created = False
    try:
        with tempfile.TemporaryDirectory(prefix="mail-", dir=root) as tmp:
            with ZipFile(io.BytesIO(payload)) as z:
                z.extractall(tmp)
            runtime = Path(tmp) / "runtime"
            with target.open("x", encoding="utf-8") as f:
                created = True
                json.dump(settings, f)

            def call(*args, data=None):
                return invoke(runtime, root, *args, data=data)

            exercise(call, settings["account"], marker)
    finally:
        if created:
            target.unlink(missing_ok=True)
        accounts.rmdir()
        require(before == snapshot())
        print("Временный профиль удалён. Рабочий профиль и журналы не изменились.")


if __name__ == "__main__":
    try:
        require(os.name == "nt" and sys.stdin.isatty() and sys.stdout.isatty())
        run(Path(sys.argv[1]), sys.argv[2], Path(os.environ["LOCALAPPDATA"]))
    except (Exception, KeyboardInterrupt):
        print(
            "Проверка остановлена. Не повторяйте запись. Сверьте папку и локальный журнал вручную."
        )
        sys.exit(1)
