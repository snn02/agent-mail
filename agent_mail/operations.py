"""Durable per-user reservations. Never store messages, keys or addresses."""

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from typing import NamedTuple
from .settings import home, require

TIMEOUT = 5


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, default=str, sort_keys=True).encode()
    ).hexdigest()


class Operation(NamedTuple):
    scope: str
    request: str
    validity: int
    nonce: str
    state: str


def account_scope(profile, name):
    return fingerprint(
        [name, profile["account"], profile["imap"], profile["policy"]["draft_folder"]]
    )


@contextmanager
def connection(write):
    path = home() / "drafts.sqlite3"
    mode = "rwc" if write else "ro"
    with (
        closing(
            sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=TIMEOUT)
        ) as db,
        db,
    ):
        if write:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                key_hash TEXT PRIMARY KEY, scope TEXT NOT NULL, request TEXT NOT NULL,
                validity INTEGER NOT NULL, nonce TEXT NOT NULL, state TEXT NOT NULL
                CHECK(state IN ('unknown','saved','refused')))""")
        yield db


def _find(db, key, scope, request=None):
    row = db.execute(
        "SELECT scope,request,validity,nonce,state FROM operations WHERE key_hash=?",
        (fingerprint(key),),
    ).fetchone()
    if row is None:
        return None
    item = Operation(*row)
    require(
        item.scope == scope and (request is None or item.request == request),
        "Ключ недоступен для этой операции.",
    )
    if (
        item.state not in ("saved", "refused", "unknown")
        or not isinstance(item.nonce, str)
        or not re.fullmatch("[a-f0-9]{32}", item.nonce)
        or type(item.validity) is not int
        or not 1 <= item.validity < 2**32
    ):
        raise sqlite3.DatabaseError
    return item


def lookup(key, scope, request=None):
    try:
        (home() / "drafts.sqlite3").stat()
    except FileNotFoundError:
        return None
    except OSError:
        raise sqlite3.OperationalError from None
    with connection(False) as db:
        return _find(db, key, scope, request)


def reserve(key, scope, request, validity):
    require(type(validity) is int and 1 <= validity < 2**32)
    require(all(re.fullmatch("[a-f0-9]{64}", v) for v in (scope, request)))
    with connection(True) as db:
        existing = _find(db, key, scope, request)
        if existing:
            return existing, False
        item = Operation(scope, request, validity, uuid.uuid4().hex, "unknown")
        db.execute(
            "INSERT INTO operations VALUES (?,?,?,?,?,?)", (fingerprint(key), *item)
        )
    # Only the process that committed this insert may issue APPEND.
    return item, True


def finish(key, item, state):
    require(state in ("saved", "refused"))
    with connection(True) as db:
        cursor = db.execute(
            "UPDATE operations SET state=? WHERE key_hash=? AND nonce=? AND state='unknown'",
            (state, fingerprint(key), item.nonce),
        )
        if cursor.rowcount != 1:
            raise sqlite3.DatabaseError
