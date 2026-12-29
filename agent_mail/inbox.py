import base64
import hashlib
import imaplib
import json
import re
import quopri
import unicodedata
from email.errors import InvalidHeaderDefect, MessageError
import sqlite3
from contextlib import closing, contextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path

from .credentials import password_from_windows, tls_context
from .settings import address, home, Problem, require, credential_for, modern

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


@contextmanager
def journal():
    # Keep the transaction until stdout has flushed, so two readers cannot race.
    with closing(sqlite3.connect(home() / "receipts.sqlite3", timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS received (token TEXT PRIMARY KEY)")
        db.execute("BEGIN IMMEDIATE")
        yield db


def remember(db, tokens):
    require(
        isinstance(tokens, list)
        and 1 <= len(tokens) <= 100
        and all(isinstance(t, str) and re.fullmatch("[0-9a-f]{64}", t) for t in tokens)
    )
    db.executemany("INSERT OR IGNORE INTO received VALUES (?)", [(t,) for t in tokens])
    return {"acknowledged": len(tokens)}


def checked(response):
    status, data = response
    if status != "OK" or not data or data[0] is None:
        raise Problem("Ошибка IMAP. Проверьте папку и доступ к ней.", 4)
    return data


def search_args(config):
    args = ["UNSEEN", "UNDELETED"]
    for key in ("since", "before"):
        if key in config:
            day = config[key]
            args += [key.upper(), f"{day.day:02}-{MONTHS[day.month - 1]}-{day.year:04}"]
    senders = {f.get("from") for f in config["filters"]}
    if len(senders) == 1 and None not in senders:
        args += ["FROM", '"' + senders.pop() + '"']
    return args


# Compatibility is limited to a display name made entirely of quoted
# encoded words. Never use a decoded name as the address.
_QUOTED_FROM = re.compile(r'"([^"\\]+)"[ \t]+<([^<>\s]+)>', re.ASCII)
_WORD = re.compile(
    r"=\?(utf-8|windows-1251|cp1251)\?([bq])\?([!-~]+)\?=", re.I | re.ASCII
)


def only_display_defects(defects):
    return all(
        isinstance(d, InvalidHeaderDefect)
        and str(d)
        in {
            "encoded word inside quoted string",
            "missing trailing whitespace after encoded-word",
        }
        for d in defects
    )


def decode_display_words(value):
    words = re.split(r"[ \t]+", value)
    require(1 <= len(words) <= 16)
    pieces = []
    charset = None
    for word in words:
        match = _WORD.fullmatch(word)
        require(match)
        encoding, mode, payload = match.groups()
        encoding = encoding.lower()
        require(charset in (None, encoding))
        charset = encoding
        if mode.lower() == "b":
            data = base64.b64decode(payload, validate=True)
            require(base64.b64encode(data).decode("ascii") == payload)
        else:
            require(
                "?" not in payload and not re.search(r"=(?![a-fA-F0-9]{2})", payload)
            )
            data = quopri.decodestring(payload.encode("ascii"), header=True)
        pieces.append(data.decode(encoding, "strict"))
    return "".join(pieces)


def parse_headers(data):
    # HEADER.FIELDS contains no mbox envelope or body. Leftovers may hide
    # another From even when the parser reports no defect.
    msg = BytesParser(policy=policy.default).parsebytes(data, headersonly=True)
    if msg.defects or msg.get_unixfrom() is not None or msg.get_payload():
        raise ValueError
    return msg


def sender_address(msg):
    raw = [v for k, v in msg.raw_items() if k.lower() == "from"]
    if len(raw) != 1 or not raw[0] or raw[0].count("@") != 1:
        return ""
    try:
        origin = msg["From"]
        if (
            len(origin.addresses) != 1
            or len(origin.groups) != 1
            or origin.groups[0].display_name is not None
        ):
            return ""
        box = origin.addresses[0]
        display = box.display_name
        if any(
            c in "@<>\ufffd" or unicodedata.category(c) in {"Cc", "Cf", "Cs"}
            for c in display
        ):
            return ""
        addr = box.addr_spec
        if not origin.defects:
            return addr if addr.isascii() and addr in raw[0] else ""
        if (
            len(raw[0]) > 2048
            or not raw[0].isascii()
            or not only_display_defects(origin.defects)
        ):
            return ""
        wire = re.sub(r"\r?\n(?=[ \t])", "", raw[0]).strip(" \t")
        match = _QUOTED_FROM.fullmatch(wire)
        if (
            not match
            or address(match[2]) != addr
            or not display.strip()
            or "=?" in display
        ):
            return ""
        return addr if decode_display_words(match[1]) == display else ""
    except (
        Problem,
        ValueError,
        TypeError,
        AttributeError,
        IndexError,
        LookupError,
        RecursionError,
        MessageError,
    ):
        return ""


def matches(rule, sender, subject):
    if "from" in rule and sender.casefold() != rule["from"].casefold():
        return False
    value = rule.get("subject", "")
    if rule.get("mode") == "starts_with":
        return subject.startswith(value)
    if rule.get("mode") == "exact":
        return subject == value
    return value.casefold() in subject.casefold()


def fetch(client, uid, section, limit):
    fields = f"(FLAGS RFC822.SIZE BODY.PEEK[{section}]<0.{limit + 1}>)"
    data = checked(client.uid("fetch", uid, fields))
    meta = b" ".join(p[0] if isinstance(p, tuple) else p for p in data if p)
    flags = re.search(rb"FLAGS\s+\(([^)]*)\)", meta, re.I)
    size = re.search(rb"RFC822\.SIZE\s+(\d+)", meta, re.I)
    if not flags or not size:
        raise Problem("IMAP не вернул флаги или размер.", 4)
    if {b"\\seen", b"\\deleted"}.intersection(flags[1].lower().split()):
        return None
    raw = next(item[1] for item in data if isinstance(item, tuple))
    if len(raw) > limit or (not section and len(raw) != int(size[1])):
        raise Problem(
            "Письмо или заголовок превышает лимит либо получено не полностью.", 4
        )
    return raw, int(size[1])


def scan(client, profile, config, db, preview=False, raw=False):
    folder = config["folder"]
    checked(client.select(f'"{folder}"', readonly=True))
    validity = client.response("UIDVALIDITY")[1][0].decode("ascii")
    if not validity.isdecimal():
        raise Problem("Сервер не сообщил UIDVALIDITY.", 4)
    scope = [
        str(Path.cwd().resolve()).casefold(),
        profile["imap"]["server"].lower(),
        profile["imap"]["port"],
        profile["account"].casefold(),
        folder,
        validity,
    ]
    uids = checked(client.uid("search", None, *search_args(config)))[0].split()
    output = {
        "account": profile["account"],
        "validity": validity,
        "checked": 0,
        "messages": [],
        "errors": [],
        "more": False,
    }
    total = 0
    for uid in uids:
        if not uid.isdigit():
            raise Problem("Сервер вернул недопустимый UID.", 4)
        number = uid.decode("ascii")
        token = hashlib.sha256(json.dumps(scope + [number]).encode()).hexdigest()
        if db.execute("SELECT 1 FROM received WHERE token=?", (token,)).fetchone():
            continue
        if len(output["messages"]) >= config["limit"] or len(output["errors"]) >= 100:
            output["more"] = True
            break
        output["checked"] += 1
        try:
            head = fetch(
                client, uid, "HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)", 65536
            )
            if head is None:
                continue
            headers, size = head
            msg = parse_headers(headers)
            sender = sender_address(msg)
            subject = str(msg.get("Subject", ""))
            found = [r["id"] for r in config["filters"] if matches(r, sender, subject)]
            if len(found) > 1:
                output["errors"].append(
                    {"uid": number, "error": "Письмо подходит нескольким фильтрам."}
                )
                continue
            if not found or config.get("select", found[0]) != found[0]:
                continue
            row = {
                "uid": number,
                "from": sender,
                "subject": subject,
                "date": str(msg.get("Date", "")),
                "filter": found[0],
                "size": size,
            }
            if (not preview or modern(profile)) and size > config["max_message_bytes"]:
                raise Problem("Превышен размер письма.", 4)
            if not preview:
                if total + size > 50 << 20:
                    output["more"] = True
                    break
                content = fetch(client, uid, "", size)
                if content is None:
                    continue
                payload = content[0]
                total += len(payload)
                row["receipt"] = token
                if raw:
                    row["eml_base64"] = base64.b64encode(payload).decode("ascii")
                else:
                    mail = BytesParser(policy=policy.default).parsebytes(payload)
                    body = mail.get_body(preferencelist=("plain", "html"))
                    row["body"] = body.get_content() if body else ""
                    row["content_type"] = body.get_content_type() if body else None
                    row["attachments"] = [
                        part.get_filename() for part in mail.iter_attachments()
                    ]
            output["messages"].append(row)
        except Problem as exc:
            output["errors"].append({"uid": number, "error": str(exc)})
        except (
            ValueError,
            StopIteration,
            LookupError,
            TypeError,
            RecursionError,
            AttributeError,
        ):
            output["errors"].append(
                {"uid": number, "error": "Некорректное письмо или ответ IMAP."}
            )
    return output


def open_imap(profile):
    endpoint = profile["imap"]
    return imaplib.IMAP4_SSL(
        endpoint["server"], endpoint["port"], timeout=30, ssl_context=tls_context()
    )


def authenticate(client, profile, *, credential_error=None):
    user = profile["account"]
    try:
        secret = password_from_windows(credential_for(profile, "imap"), user)
    except (Problem, OSError, UnicodeError):
        if credential_error is not None:
            raise credential_error from None
        raise
    checked(client.login(user, secret))


@contextmanager
def mailbox(profile):
    with open_imap(profile) as client:
        authenticate(client, profile)
        yield client


def receive(profile, config, db, **flags):
    with mailbox(profile) as client:
        if config is None:
            return {"connected": True}
        return scan(client, profile, config, db, **flags)
