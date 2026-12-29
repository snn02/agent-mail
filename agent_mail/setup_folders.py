"""Interactive, owner-only folder setup. No message data or SMTP."""

import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from pathlib import Path

from . import drafts, history, settings
from .inbox import mailbox, checked
from .settings import Problem, require, label

ROLES = ("Входящие", "Отправленные", "Черновики")
NORMAL = {
    b"\\marked",
    b"\\unmarked",
    b"\\haschildren",
    b"\\hasnochildren",
    b"\\noinferiors",
    b"\\subscribed",
}
LIST = re.compile(
    rb'\(([^()]*)\) (?:NIL|"(?:[^"\\]|\\[\\"])") (?:"([^"\\]+)"|([^ (){}"%*\\]+))'
)
BAD = "Сервер вернул неполные или противоречивые сведения о папках. Уточните настройки у администратора."
STALE = "Настройки изменились. Закройте редактор и запустите мастер заново."


def tell(message):
    print(message, file=sys.stderr, flush=True)


def choose(question, maximum):
    tell(question + " (Enter или 0 — отмена)")
    raw = sys.stdin.readline(32)
    require(not raw or raw.endswith("\n"), "Слишком длинный ответ.")
    answer = raw.strip()
    if answer in ("", "0"):
        raise Cancelled
    require(
        answer in {str(n) for n in range(1, maximum + 1)},
        "Неверный номер. Настройки не изменены.",
    )
    return int(answer)


class Cancelled(Exception):
    pass


def catalog(rows):
    require(isinstance(rows, list) and 0 < len(rows) <= 2048, BAD)
    result = {}
    for row in rows:
        require(isinstance(row, bytes) and len(row) <= 2048, BAD)
        match = LIST.fullmatch(row)
        require(match, BAD)
        flags = match[1].lower().split()
        raw = match[2] or match[3]
        require(raw.isascii(), BAD)
        name = settings.folder_name(raw.decode("ascii"))
        require(name not in result, BAD)
        result[name] = -1
        if b"\\noselect" in flags or b"\\nonexistent" in flags:
            continue
        special = set(flags) - NORMAL
        role = None
        if name == "INBOX" and special in (set(), {b"\\inbox"}):
            role = 0
        elif name != "INBOX" and special in ({b"\\sent"}, {b"\\drafts"}):
            role = 1 if b"\\sent" in flags else 2
            require(flags.count((b"\\sent", b"\\drafts")[role - 1]) == 1, BAD)
        elif special.intersection({b"\\sent", b"\\drafts", b"\\inbox"}):
            raise Problem(BAD, 4)
        if role is not None:
            require(not set(name).intersection("*%"), BAD)
            label(name)
        result[name] = role
    return result


def pick(items, role):
    names = [key for key, kind in items.items() if kind == role]
    require(
        names,
        f"{ROLES[role]}: сервер не подтвердил назначение. Уточните специальные папки у администратора.",
    )
    require(len(names) <= 20, BAD)
    titles = [label(key) for key in names]
    require(
        len({unicodedata.normalize("NFC", s).casefold() for s in titles}) == len(names),
        BAD,
    )
    if len(names) == 1:
        tell(f"{ROLES[role]} — {titles[0]}")
        return names[0]
    for i, title in enumerate(titles, 1):
        tell(f"{i}. {title}")
    return names[choose(f"{ROLES[role]}: выберите номер папки.", len(names)) - 1]


def plan(original, items, action):
    result = copy.deepcopy(original)
    policy = result.setdefault("policy", {})
    names = policy.setdefault("allowed_read_folders", ["INBOX"])
    names[:] = [settings.folder_name(n) for n in names]
    if action in (1, 3):
        for role in (0, 1):
            name = pick(items, role)
            if name not in names:
                names.append(name)
        for old in list(names):
            if old not in items:
                tell(
                    f"Сервер не показал ранее разрешённую папку «{label(old)}». Она может быть временно недоступна."
                )
                choose(
                    "1 — исключить её из чтения. Для сохранения прежних прав отмените настройку.",
                    1,
                )
                names.remove(old)
    if action in (2, 3):
        policy["draft_folder"] = pick(items, 2)
        if settings.effective_mode(original) == "read-only":
            result["mode"] = "drafts"
    policy["allow_history"] = True
    if settings.can_attach(result) and not settings.can_attach(original):
        choose(
            "1 — разрешить также скачивание вложений. Это право уже задано в профиле и включится вместе с историей.",
            1,
        )
    require(
        len(names) <= 8,
        "Для истории допустимо до восьми папок. Выберите более узкий профиль.",
    )
    for name in names:
        require(
            items.get(settings.folder_name(name), -1) != -1
            and not set(name).intersection("*%"),
            "Папка чтения не подтверждена. Проверьте настройку истории.",
        )
    checked_profile = settings.validate_account(copy.deepcopy(result), "imap")
    history.authorized_folders(checked_profile)
    require(
        settings.can_send(checked_profile) == settings.can_send(original)
        and settings.can_raw(checked_profile)
        == settings.can_raw(settings.validate_account(copy.deepcopy(original), "imap")),
        "Изменились права отправки или исходных писем.",
    )
    return result


def describe(raw):
    obj = settings.validate_account(copy.deepcopy(raw), "imap")
    p = obj["policy"]
    tell(
        "Чтение — " + ", ".join("«" + label(n) + "»" for n in p["allowed_read_folders"])
    )
    tell("История всех этих папок — " + ("да" if settings.can_history(obj) else "нет"))
    tell(
        "Запись ответов — "
        + (label(p["draft_folder"]) if settings.can_draft(obj) else "нет")
    )
    tell(
        "Отправка — "
        + ("да" if settings.can_send(obj) else "нет")
        + ". Выдача оригиналов — "
        + ("да" if settings.can_raw(obj) else "нет")
    )

    tell(
        "Скачивание вложений из истории — "
        + ("да" if settings.can_attach(obj) else "нет")
    )
    if p.get("allow_large_headers"):
        tell("Поиск заголовков крупных писем — да")
    if settings.can_raw(obj):
        tell(settings.RAW_WARNING)


def probe(client, items, result):
    policy = result["policy"]
    for folder in policy["allowed_read_folders"]:
        exact = catalog(checked(drafts.list_target(client, folder)))
        require(exact == {folder: items[folder]}, BAD)
        status, count = history.select_readonly(client, folder)
        if (
            status != "OK"
            or not isinstance(count, list)
            or len(count) != 1
            or not isinstance(count[0], bytes)
            or not re.fullmatch(rb"0|[1-9][0-9]{0,9}", count[0])
            or int(count[0]) > history.MAX_UID
        ):
            raise Problem(
                "Сервер не разрешил проверить папку чтения. Настройки не изменены.", 4
            )
        history.number(client, "UIDVALIDITY")
    if settings.can_draft(result):
        target = policy["draft_folder"]
        require(
            items.get(target) == 2,
            "Сервер не подтвердил папку черновиков. Выберите совместную настройку.",
        )
        drafts.check_folder(client, target)


def snapshot(path, limit=1048576):
    require(
        not path.is_symlink()
        and path.is_file()
        and path.stat().st_nlink == 1
        and path.stat().st_size <= limit,
        "Нужен обычный файл профиля или резервная копия до 1 МиБ.",
    )
    return path.read_bytes()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def replace_file(path, expected, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        require(snapshot(path, 1048706) == expected, STALE)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def decode(raw):
    try:
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=settings.pairs)
        require(
            isinstance(obj, dict) and settings.modern(obj),
            "Старый профиль нельзя менять автоматически. Создайте отдельный профиль с явными правами.",
        )
        settings.validate_account(copy.deepcopy(obj), "imap")
        return obj
    except (ValueError, RecursionError, KeyError, TypeError):
        raise Problem("Проверьте формат настроек или резервной копии.") from None


def write_change(path, old, new, restore):
    require(len(new) <= 1048576, "Слишком большой профиль.")
    lock = path.with_suffix(".setup-lock")
    try:
        handle = lock.open("xb")
    except FileExistsError:
        raise Problem(
            "Уже идёт настройка. Если мастер прервался, проверьте профиль и файл .setup-lock."
        ) from None
    try:
        with handle:
            require(snapshot(path) == old, STALE)
            if not restore:
                backup = path.with_suffix(".folder-backup")
                body = (digest(new) + " " + digest(old) + "\n").encode() + old
                previous = snapshot(backup, 1048706) if backup.exists() else None
                replace_backup(backup, body)
            try:
                replace_file(path, old, new)
            except BaseException:
                if not restore and previous is not None and snapshot(path) == old:
                    replace_file(backup, body, previous)
                raise
    finally:
        lock.unlink(missing_ok=True)


def replace_backup(backup, body):
    require(not backup.is_symlink(), "Недопустимый путь резервной копии.")
    if backup.exists():
        replace_file(backup, snapshot(backup, 1048706), body)
    else:
        with backup.open("xb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())


def wizard(name, restore):
    require(
        sys.stdin.isatty() and sys.stderr.isatty() and sys.stdout.isatty(),
        "Откройте мастер лично в терминале без перенаправления ввода и вывода.",
    )
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", name), "Неверное имя профиля.")
    path = settings.home() / "accounts" / (name + ".json")
    old = snapshot(path)
    original = decode(old)
    tell(f"Профиль {name}. Сейчас")
    describe(original)
    if restore:
        backup = path.with_suffix(".folder-backup")
        require(backup.exists(), "Для профиля нет резервной копии.")
        header, _, new = snapshot(backup, 1048706).partition(b"\n")
        require(
            header == (digest(old) + " " + digest(new)).encode(),
            "Копия повреждена или профиль изменён после настройки. Автоматический возврат остановлен.",
        )
        proposed = decode(new)
        require(
            all(
                original.get(k) == proposed.get(k)
                for k in set(original) | set(proposed)
                if k not in ("policy", "mode")
            ),
            STALE,
        )
        current_mode = settings.effective_mode(original)
        prior_mode = settings.effective_mode(proposed)
        require(
            (
                current_mode == prior_mode
                or (current_mode, prior_mode) == ("drafts", "read-only")
            )
            and all(
                original.get("policy", {}).get(k) == proposed.get("policy", {}).get(k)
                for k in (
                    "allow_raw_messages",
                    "allow_attachments",
                    "allow_large_headers",
                    "since",
                    "before",
                    "limit",
                    "max_message_bytes",
                )
            ),
            STALE,
        )
        tell("Возврат к предыдущим правам без подключения к почте")
        describe(proposed)
    else:
        tell(
            "История откроет доступ и к прочитанным письмам. Для ответов нужна история. Ограничения на размер, даты и отправку сохраняются."
        )
        action = choose(
            "1 — история входящих и отправленных, 2 — ответы в черновиках с историей текущих папок, 3 — всё вместе.",
            3,
        )
        if action == 1 and not settings.can_history(original):
            require(
                settings.effective_mode(original) == "read-only"
                or "draft_folder" not in original.get("policy", {}),
                "В профиле уже задана папка ответов. История включит и запись. Если нужны оба права, запустите мастер снова и выберите 3.",
            )
        choose("1 — разрешить запрос списка папок на сервере. Письма не читаются.", 1)
        with mailbox(original) as client:
            items = catalog(checked(client.list('""', '"*"')))
            proposed = plan(original, items, action)
            tell("После настройки")
            describe(proposed)
            choose(
                "1 — проверить перечисленные папки на сервере без чтения писем и пробной записи.",
                1,
            )
            probe(client, items, proposed)
        if original == proposed:
            tell("Папки проверены. Изменений нет.")
            return "unchanged"
        new = (json.dumps(proposed, ensure_ascii=False, indent=2) + "\n").encode()
        tell(
            "Будет сохранена одна предыдущая версия. Старые идентификаторы поиска могут стать недействительны."
        )
    tell(
        "Для применения показанных прав введите ДА. Любой другой ответ отменит изменение."
    )
    if sys.stdin.readline(16) != "ДА\n":
        raise Cancelled
    write_change(path, old, new, restore)
    tell(
        "Профиль восстановлен."
        if restore
        else f"Сохранено. Для возврата: agent-mail setup-folders --account {name} --restore"
    )
    return "restored" if restore else "saved"


def run(name, restore):
    try:
        return wizard(name, restore)
    except OSError as exc:
        if isinstance(exc, (PermissionError, FileNotFoundError)):
            raise Problem(
                "Не удалось открыть или сохранить профиль. Проверьте доступ и наличие файла.",
                1,
            ) from None
        raise
    except Cancelled:
        tell("Отменено. Профиль не изменён.")
        return "cancelled"
