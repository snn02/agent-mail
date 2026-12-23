"""Bounded read-only history. References are locators, never authorizations."""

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
