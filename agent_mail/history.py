"""Bounded read-only history. References are locators, never authorizations."""

import base64
import imaplib
from contextlib import contextmanager
import unicodedata
from .inbox import mailbox
import hashlib
import json
import re
from datetime import date

from .settings import Problem, require, can_history

MAX_UID = 2**32 - 1


def period(profile, since, before):
    policy = profile["policy"]
    require(
        since < before
        and (before - since).days <= 366
        and since >= policy.get("since", date.min)
        and before <= policy.get("before", date.max),
        "Период вне разрешённых границ.",
    )


def scope(profile, name, kind, payload, filters):
    # Not a MAC. Re-check the current profile and IMAP state for every lookup.
    fields = [
        name,
        profile["account"],
        profile["imap"],
        profile["policy"],
        kind,
        payload,
        filters,
    ]
    return hashlib.sha256(
        json.dumps(fields, default=str, sort_keys=True).encode()
    ).hexdigest()


def reference(profile, name, folder, validity, uid, since, before, filters=None):
    idx = profile["policy"]["allowed_read_folders"].index(folder)
    kind = "m1" if filters is None else "c1"
    payload = f"{idx}.{validity}.{uid}.{since.isoformat()}.{before.isoformat()}"
    return f"{kind}.{payload}.{scope(profile, name, kind, payload, filters)}"


def resolve(profile, name, value, filters=None):
    require(can_history(profile), "История недоступна для профиля.")
    require(
        isinstance(value, str)
        and len(value) <= 150
        and re.fullmatch(
            r"[mc]1\.[0-9]{1,2}\.[1-9][0-9]{0,9}\.[1-9][0-9]{0,9}\.[0-9-]{10}\.[0-9-]{10}\.[a-f0-9]{64}",
            value,
        )
    )
    _, idx, validity, uid, start, end, _ = value.split(".")
    folders = profile["policy"]["allowed_read_folders"]
    require(int(idx) < len(folders) and max(int(validity), int(uid)) <= MAX_UID)
    try:
        since, before = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise Problem("Некорректный период ссылки.") from None
    period(profile, since, before)
    parts = (folders[int(idx)], int(validity), int(uid), since, before)
    require(
        value == reference(profile, name, *parts, filters),
        "Ссылка устарела. Повторите поиск.",
    )
    return parts


def check_validity(actual, expected):
    if actual != expected:
        raise Problem("Папка изменилась. Повторите поиск.", 4)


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


def authorized_folders(profile):
    require(can_history(profile), "История недоступна для профиля.")
    names = profile["policy"]["allowed_read_folders"]
    titles = {name: label(name) for name in names}
    require(
        len({unicodedata.normalize("NFC", s).casefold() for s in titles.values()})
        == len(names),
        "Неоднозначные имена папок.",
    )
    return titles


@contextmanager
def session(profile, out, key="messages"):
    try:
        with mailbox(profile) as client:
            yield client
    except (OSError, imaplib.IMAP4.error, Problem):
        if not out[key]:
            raise
        out["errors"].append("Не все данные получены. Повторите запрос.")


def folders(profile):
    titles = authorized_folders(profile)
    result = []
    out = {"folders": result, "errors": []}
    with session(profile, out, "folders") as client:
        for name, title in titles.items():
            status, _ = client.select(f'"{name}"', readonly=True)
            if status == "OK":
                result.append({"folder": name, "name": title})
            elif status != "NO":
                raise Problem("Ошибка проверки папок.", 4)
    return out
