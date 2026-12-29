"""Trusted endpoints and untrusted per-run JSON are deliberately separate."""

import base64
import json
import os
import re
import sys
from datetime import date
from pathlib import Path


class Problem(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def require(condition, message="Проверьте поля и типы JSON по примеру из README."):
    if not condition:
        raise Problem(message)


def pairs(items):
    result = dict(items)
    require(len(items) == len(result), "Повтор ключа в JSON.")
    return result


def read_json(path):
    try:
        if path == "-":
            require(not sys.stdin.isatty(), "Передайте JSON через канал stdin.")
            raw = sys.stdin.buffer.read(1048577)
        else:
            with open(path, "rb") as stream:
                raw = stream.read(1048577)
        require(len(raw) <= 1048576, "JSON превышает 1 МиБ.")
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=pairs)
        require(isinstance(obj, dict))
        return obj
    except (OSError, ValueError, RecursionError):
        raise Problem("Проверьте путь, доступ и формат JSON UTF-8.") from None


def address(value):
    # Conservative ASCII subset. No display names, quoted strings, lists or commands.
    require(
        isinstance(value, str)
        and len(value) <= 254
        and re.fullmatch(
            r"[a-zA-Z0-9_%+-]+(?:\.[a-zA-Z0-9_%+-]+)*@[A-Za-z0-9.-]+", value
        )
        and len(value.split("@")[0]) <= 64
        and hostname(value.split("@")[1]),
        "Нужен один адрес вида user@example.com.",
    )
    return value


def hostname(name):
    return (
        isinstance(name, str)
        and "." in name
        and len(name) <= 253
        and all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in name.split(".")
        )
    )


def line(value):
    return (
        isinstance(value, str)
        and value.strip()
        and value.isprintable()
        and len(value) <= 512
    )


def home():
    return Path(os.environ["LOCALAPPDATA"]) / "agent-mail"


def modern(profile):
    return not {"mode", "credential_targets", "policy"}.isdisjoint(profile)


def effective_mode(profile):
    if modern(profile):
        return profile.get("mode", "read-only")
    return "full" if "smtp" in profile else "read-only"


def can_send(profile):
    return effective_mode(profile) == "full" and "smtp" in profile


def capabilities(profile):
    return {
        "mode": effective_mode(profile),
        "read": "imap" in profile,
        "raw": can_raw(profile),
        "draft_local": True,
        "send": can_send(profile),
        "server_checked": False,
    }


def credential_for(profile, protocol):
    if "credential_targets" in profile:
        return profile["credential_targets"][protocol]
    return profile["credential_target"]


def account(name, protocol=None):
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", name), "Неверное имя профиля.")
    try:
        obj = read_json(home() / "accounts" / (name + ".json"))
    except Problem:
        raise Problem(
            "Проверьте почтовый профиль, режим и параметры подключений."
        ) from None
    return validate_account(obj, protocol)


def validate_account(obj, protocol=None):
    try:
        require(
            set(obj)
            <= {
                "account",
                "credential_target",
                "credential_targets",
                "policy",
                "mode",
                "imap",
                "smtp",
            }
        )
        if modern(obj):
            obj["policy"] = read_policy(obj.get("policy", {}))
        address(obj["account"])
        require(effective_mode(obj) in ("read-only", "drafts", "full"))
        endpoints = {"imap", "smtp"}.intersection(obj)
        require(endpoints)
        for key in endpoints:
            endpoint = obj[key]
            require(
                isinstance(endpoint, dict)
                and set(endpoint) == {"server", "port"}
                and hostname(endpoint["server"])
            )
            require(type(endpoint["port"]) is int and 1 <= endpoint["port"] <= 65535)
        if "credential_targets" in obj:
            targets = obj["credential_targets"]
            require(
                "credential_target" not in obj
                and isinstance(targets, dict)
                and set(targets) == endpoints
            )
            require(all(line(value) for value in targets.values()))
        else:
            require(line(obj["credential_target"]))
    except (Problem, KeyError, TypeError):
        raise Problem(
            "Проверьте почтовый профиль, режим и параметры подключений."
        ) from None
    if protocol is not None:
        require(protocol in endpoints, "Транспорт не настроен в профиле.")
    return obj


def folder_name(name):
    require(line(name) and name.isascii() and '"' not in name and "\\" not in name)
    return "INBOX" if name.upper() == "INBOX" else name


def validate_bounds(obj):
    for key, upper in (("limit", 100), ("max_message_bytes", 50 << 20)):
        if key in obj:
            require(type(obj[key]) is int and 1 <= obj[key] <= upper)
    for key in ("since", "before"):
        if key in obj:
            value = obj[key]
            require(
                isinstance(value, str)
                and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
            )
            try:
                obj[key] = date.fromisoformat(value)
            except ValueError:
                raise Problem("Дата должна иметь вид YYYY-MM-DD.") from None
    if "since" in obj and "before" in obj:
        require(obj["since"] < obj["before"], "since должна предшествовать before.")


def read_policy(obj):
    require(
        isinstance(obj, dict)
        and set(obj)
        <= {
            "allowed_read_folders",
            "allow_raw_messages",
            "allow_attachments",
            "allow_history",
            "allow_large_headers",
            "draft_folder",
            "limit",
            "max_message_bytes",
            "since",
            "before",
        }
    )
    folders = obj.setdefault("allowed_read_folders", ["INBOX"])
    require(isinstance(folders, list) and folders)
    names = [folder_name(name) for name in folders]
    require(len(names) == len(set(names)))
    obj["allowed_read_folders"] = names
    require(type(obj.setdefault("allow_raw_messages", False)) is bool)
    require(type(obj.get("allow_history", False)) is bool)
    require(type(obj.get("allow_large_headers", False)) is bool)
    require(
        not obj.get("allow_large_headers") or obj.get("allow_history"),
        "Для поиска крупных писем нужна история.",
    )
    require(type(obj.get("allow_attachments", False)) is bool)
    if "draft_folder" in obj:
        wire = folder_name(obj["draft_folder"])
        require(wire != "INBOX" and "*" not in wire and "%" not in wire)
        label(wire)
    if obj.get("allow_history"):
        require(len(names) <= 8, "Для истории разрешено до восьми папок.")
    validate_bounds(obj)
    return obj


def can_raw(profile):
    return "imap" in profile and (
        not modern(profile) or profile["policy"]["allow_raw_messages"]
    )


def authorize_read(profile, obj, raw):
    require(not raw or can_raw(profile), "Выдача MIME запрещена профилем.")
    if not modern(profile):
        return query(obj)
    limits = profile["policy"]
    folder = folder_name(obj.get("folder", "INBOX"))
    require(folder in limits["allowed_read_folders"], "Папка запрещена профилем.")
    obj["folder"] = folder
    for key, default in (("limit", 20), ("max_message_bytes", 30 << 20)):
        if key in limits:
            obj.setdefault(key, min(default, limits[key]))
    config = query(obj)
    for key in ("limit", "max_message_bytes"):
        require(
            key not in limits or config[key] <= limits[key], "Превышен лимит профиля."
        )
    if "since" in limits:
        require(
            config.setdefault("since", limits["since"]) >= limits["since"],
            "Начало периода запрещено профилем.",
        )
    if "before" in limits:
        require(
            config.setdefault("before", limits["before"]) <= limits["before"],
            "Конец периода запрещён профилем.",
        )
    if "since" in config and "before" in config:
        require(config["since"] < config["before"], "Период вне разрешённых границ.")
    return config


def query(obj):
    require(
        set(obj)
        <= {
            "folder",
            "since",
            "before",
            "limit",
            "max_message_bytes",
            "from",
            "subject",
            "filters",
            "select",
        }
    )
    folder_name(obj.setdefault("folder", "INBOX"))
    obj.setdefault("limit", 20)
    obj.setdefault("max_message_bytes", 30 << 20)
    validate_bounds(obj)
    if "filters" in obj:
        require("from" not in obj and "subject" not in obj)
    else:
        obj["filters"] = [
            dict(id="default", **{k: obj[k] for k in ("from", "subject") if k in obj})
        ]
    rules = obj["filters"]
    require(isinstance(rules, list) and 1 <= len(rules) <= 100)
    ids = set()
    for rule in rules:
        require(
            isinstance(rule, dict) and set(rule) <= {"id", "from", "subject", "mode"}
        )
        require(
            line(rule.get("id")) and rule["id"] not in ids,
            "Проверьте идентификаторы фильтров.",
        )
        ids.add(rule["id"])
        if "from" in rule:
            address(rule["from"])
        if "subject" in rule:
            require(line(rule["subject"]))
        require(rule.get("mode", "contains") in ("contains", "exact", "starts_with"))
    require(
        "select" not in obj or (line(obj["select"]) and obj["select"] in ids),
        "Неизвестный фильтр.",
    )
    return obj


RAW_WARNING = (
    "Оригиналы писем могут содержать вложения даже при запрете отдельного скачивания."
)


def can_attach(profile):
    return (
        can_history(profile)
        and profile["policy"].get("allow_attachments", False) is True
    )


def can_history(profile):
    return (
        "imap" in profile
        and profile.get("policy", {}).get("allow_history", False) is True
    )


def label(wire):
    # Decode only canonical IMAP4rev1 modified UTF-7. Never send a decoded name.
    def decode(match):
        data = match[1]
        if not data:
            return "&"
        try:
            raw = base64.b64decode(
                data.replace(",", "/") + "=" * (-len(data) % 4), validate=True
            )
            out = raw.decode("utf-16-be")
        except ValueError:
            raise Problem("Некорректное имя папки IMAP.") from None
        require(
            out
            and all(not ch.isascii() for ch in out)
            and base64.b64encode(raw).decode().rstrip("=").replace("/", ",") == data
        )
        return out

    require(
        re.fullmatch(r"(?:[^&]|&[a-zA-Z0-9+,]*-)+", wire)
        and not re.search(r"&[A-Za-z0-9+,]+-&[A-Za-z0-9+,]+-", wire)
    )
    title = re.sub(r"&([A-Za-z0-9+,]*)-", decode, wire)
    require(title.isprintable() and title == title.strip())
    return title


def can_draft(profile):
    return (
        can_history(profile)
        and effective_mode(profile) in ("drafts", "full")
        and "draft_folder" in profile["policy"]
    )
