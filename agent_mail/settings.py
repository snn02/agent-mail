"""Trusted endpoints and untrusted per-run JSON are deliberately separate."""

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


def account(name, protocol):
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", name), "Неверное имя профиля.")
    try:
        obj = read_json(home() / "accounts" / (name + ".json"))
        require(set(obj) <= {"account", "credential_target", "imap", "smtp"})
        address(obj["account"])
        require(line(obj["credential_target"]))
        endpoint = obj[protocol]
        require(set(endpoint) == {"server", "port"} and hostname(endpoint["server"]))
        require(type(endpoint["port"]) is int and 1 <= endpoint["port"] <= 65535)
        return obj
    except (Problem, KeyError, TypeError):
        raise Problem(
            "Проверьте профиль и настройки "
            + protocol.upper()
            + " в %LOCALAPPDATA%\\agent-mail\\accounts."
        ) from None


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
    folder = obj.setdefault("folder", "INBOX")
    require(
        line(folder) and folder.isascii() and '"' not in folder and "\\" not in folder
    )
    for key, default, upper in (
        ("limit", 20, 100),
        ("max_message_bytes", 30 << 20, 50 << 20),
    ):
        value = obj.setdefault(key, default)
        require(type(value) is int and 1 <= value <= upper)
    for key in ("since", "before"):
        if key in obj:
            try:
                require(
                    isinstance(obj[key], str)
                    and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", obj[key])
                )
                obj[key] = date.fromisoformat(obj[key])
            except ValueError:
                raise Problem("Дата должна иметь вид YYYY-MM-DD.") from None
    if "since" in obj and "before" in obj:
        require(obj["since"] < obj["before"], "since должна предшествовать before.")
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
