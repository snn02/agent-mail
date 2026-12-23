"""Server-side reply drafts, separate from SMTP and queue receipts."""

import re
import imaplib
from . import operations
from .settings import account
from .operations import fingerprint
from email.parser import BytesParser
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from .history import peek, MAX_UID, HISTORY_MAX, candidates
from .history import selected, ID_PATTERN, authorized_folders, resolve, examine, expect
from .history import number, select_readonly
from .inbox import open_imap, authenticate
from .inbox import mailbox, MONTHS, checked
from .settings import read_json, address, line, Problem, can_draft, require


def destination(client, profile):
    require(can_draft(profile), "Запись черновика запрещена профилем.")
    name = profile["policy"]["draft_folder"]
    verify_role(name, checked(list_target(client, name)))
    return examine(client, name)


def list_target(client, name):
    return client.list('""', f'"{name}"')


def verify_role(name, data):
    expect(len(data) == 1 and isinstance(data[0], bytes) and len(data[0]) <= 2048)
    # Exact IMAP4rev1 LIST only. Reject literals, extensions and ambiguous roles.
    match = re.fullmatch(
        rb'\(([^()]*)\) (?:NIL|"(?:[^"\\]|\\[\\"])") (?:"([^"\\]+)"|([^ (){}"%*\\]+))',
        data[0],
    )
    expect(match and (match[2] or match[3]) == name.encode("ascii"))
    attrs = match[1].lower().split()
    expect(
        attrs.count(b"\\drafts") == 1
        and set(attrs)
        <= {
            b"\\drafts",
            b"\\marked",
            b"\\unmarked",
            b"\\haschildren",
            b"\\hasnochildren",
            b"\\noinferiors",
            b"\\subscribed",
        }
    )


MAX_TEXT = 64 * 1024


def validate_key(data):
    require(
        isinstance(data.get("key"), str) and re.fullmatch("[0-9a-f]{32}", data["key"]),
        "Нужен ключ операции из 32 шестнадцатеричных цифр.",
    )


def request(profile, name, path, create=False):
    require(can_draft(profile), "Запись черновика запрещена профилем.")
    authorized_folders(profile)
    data = read_json(path)
    required = {"id", "key", "to", "subject", "body"}
    if create:
        required.add("confirmation")
        require(
            isinstance(data.get("confirmation"), str)
            and re.fullmatch("[a-f0-9]{64}", data["confirmation"])
        )
    require(set(data) == required)
    validate_key(data)
    address(data["to"])
    text = data["body"]
    require(
        line(data["subject"])
        and data["subject"] == data["subject"].strip()
        and isinstance(text, str)
        and text.strip()
        and "\x00" not in text
    )
    try:
        probe = EmailMessage(policy=SMTP)
        probe["Subject"] = data["subject"]
        encoded = probe.as_bytes(policy=SMTP.clone(max_line_length=998))
        require(
            str(BytesParser(policy=SMTP).parsebytes(encoded)["Subject"])
            == data["subject"]
        )
        require(len(text.encode()) <= MAX_TEXT, "Текст превышает 64 КиБ.")
    except (UnicodeError, ValueError, LookupError):
        raise Problem("Некорректный текст.") from None
    return data, resolve(profile, name, data["id"])


def valid_identifier(value):
    if not ID_PATTERN.fullmatch(value):
        return False
    left, right = value[1:-1].split("@")
    return all(left.split(".")) and all(
        part and not part.startswith("-") and not part.endswith("-")
        for part in right.split(".")
    )


def identifiers(header, field):
    values = [v for k, v in header.raw_items() if k.lower() == field]
    if not values:
        return []
    require(len(values) == 1)
    items = values[0].split()
    require(0 < len(items) <= 50 and len(set(items)) == len(items))
    require(all(valid_identifier(item) for item in items))
    return items


def prepare(client, profile, name, data, parts):
    _, _, uid, since, before = parts
    row, head = selected(client, profile, name, parts)
    parents = identifiers(head, "message-id")
    require(len(parents) == 1, "Нет однозначного Message-ID.")
    parent = parents[0]
    refs = identifiers(head, "references")
    prior = identifiers(head, "in-reply-to")
    if not refs and len(prior) == 1:
        refs = prior
    require(parent not in refs and parent not in prior)
    require(
        unique_parent(client, parent, uid, since, before),
        "Не удалось однозначно определить исходное письмо.",
    )
    validity = destination(client, profile)
    proof = fingerprint(
        [
            name,
            profile,
            validity,
            [(k, v) for k, v in head.raw_items()],
            {k: v for k, v in data.items() if k != "confirmation"},
        ]
    )
    return {
        "confirmation": proof,
        "validity": validity,
        "parent": parent,
        "references": " ".join([*refs, parent]),
        "source": {
            "folder": row["folder"],
            "from": row["from"],
            "subject": row["subject"],
        },
    }


def validate_hits(hits):
    expect(
        isinstance(hits, list)
        and len(hits) == 1
        and isinstance(hits[0], bytes)
        and len(hits[0]) <= 16384
    )
    if hits[0]:
        tokens = hits[0].split(b" ")
        expect(
            len(set(tokens)) == len(tokens)
            and all(
                re.fullmatch(rb"[1-9]\d{0,9}", token) and int(token) <= MAX_UID
                for token in tokens
            )
        )


def unique_parent(client, parent, uid, since, before, *, strict=False):
    # Strictly bounded syntax before quoting. Search the same folder and period.
    unique = checked(
        client.uid(
            "search",
            None,
            "UNDELETED",
            "SINCE",
            imap_day(since),
            "BEFORE",
            imap_day(before),
            "HEADER",
            "Message-ID",
            f'"{parent}"',
        )
    )
    if strict:
        validate_hits(unique)
    return unique == [str(uid).encode()]


def imap_day(day):
    return f"{day.day:02}-{MONTHS[day.month - 1]}-{day.year:04}"


def message_id(profile, nonce):
    return f"<{nonce}@{profile['account'].split('@')[1]}>"


def render(profile, data, prepared, nonce):
    msg = EmailMessage(policy=SMTP)
    msg["From"] = profile["account"]
    msg["To"] = data["to"]
    msg["Date"] = formatdate(usegmt=True)
    msg["Subject"] = data["subject"]
    msg["Message-ID"] = message_id(profile, nonce)
    msg["In-Reply-To"] = prepared["parent"]
    msg["References"] = prepared["references"]
    msg.set_content(data["body"], charset="utf-8", cte="base64")
    raw = msg.as_bytes(policy=SMTP.clone(max_line_length=998))
    require(
        len(raw) <= 128 * 1024 and all(len(line) <= 998 for line in raw.split(b"\r\n"))
    )
    return raw


def preview(profile, name, path):
    data, parts = request(profile, name, path)
    with mailbox(profile) as client:
        prepared = prepare(client, profile, name, data, parts)
    render(profile, data, prepared, "0" * 32)
    return {
        **data,
        "from": profile["account"],
        "folder": profile["policy"]["draft_folder"],
        "source": prepared["source"],
        "confirmation": prepared["confirmation"],
        "saved": False,
    }


class WriteError(Problem):
    def __init__(self, state, message, code):
        super().__init__(message, code)
        self.state = state


def recorded(key, state):
    if state == "saved":
        return {"key": key, "saved": True, "state": "saved"}
    if state == "refused":
        raise WriteError("refused", "сервер отклонил запись черновика.", 4)
    raise WriteError("unknown", "проверьте draft status. Не повторяйте запись.", 5)


def create(profile, name, path):
    data, parts = request(profile, name, path, create=True)
    key = data["key"]
    scope = operations.account_scope(profile, name)
    digest = fingerprint(data)
    previous = operations.lookup(key, scope, digest)
    if previous:
        return recorded(key, previous.state)
    state = None
    try:
        with mailbox(profile) as client:
            prepared = prepare(client, profile, name, data, parts)
            require(
                data["confirmation"] == prepared["confirmation"],
                "Повторите просмотр и согласование.",
            )
            render(profile, data, prepared, "0" * 32)
            require(account(name, "imap") == profile, "Профиль изменён.")
            item, won = operations.reserve(key, scope, digest, prepared["validity"])
            state = item.state
            if won:
                raw = render(profile, data, prepared, item.nonce)
                folder = profile["policy"]["draft_folder"]
                result, _ = client.append(f'"{folder}"', r"(\Draft)", None, raw)
                if result in ("OK", "NO"):
                    outcome = "saved" if result == "OK" else "refused"
                    operations.finish(key, item, outcome)
                    state = outcome
    except (Exception, KeyboardInterrupt):
        # Before commitment retain normal CLI errors. After commitment never
        # retry, even if the server response, local result or logout was lost.
        if state is None:
            raise
    return recorded(key, state)


def draft_headers(client, profile, item, section, *, strict=False):
    if destination(client, profile) != item.validity:
        return None
    expected = message_id(profile, item.nonce)
    policy = profile["policy"]
    args = ["UNDELETED", "DRAFT"]
    for field in ("since", "before"):
        if field in policy:
            args.extend((field.upper(), imap_day(policy[field])))
    hits = checked(
        client.uid("search", None, *args, "HEADER", "Message-ID", f'"{expected}"')
    )
    if strict:
        validate_hits(hits)
    if (
        len(hits) != 1
        or not isinstance(hits[0], bytes)
        or not re.fullmatch(rb"[1-9]\d{0,9}", hits[0])
    ):
        return None
    uid = int(hits[0])
    if uid > MAX_UID:
        return None
    maximum = min(policy.get("max_message_bytes", 128 * 1024), 128 * 1024)
    result = peek(client, uid, section, min(maximum, 1024), draft=True)
    if result is None:
        return None
    raw, size, _ = result
    if not len(raw) <= size <= maximum:
        return None
    # IMAP HEADER is a substring search. The caller must check exact IDs.
    return raw


def observe(client, profile, item):
    raw = draft_headers(client, profile, item, "HEADER.FIELDS (MESSAGE-ID)")
    if raw is None:
        return False
    expected = message_id(profile, item.nonce)
    return bool(
        re.fullmatch(
            rb"(?i:message-id):[ \t]*"
            + re.escape(expected.encode())
            + rb"[ \t]*\r\n\r\n",
            raw,
        )
    )


def link_fields(raw, required, *, own=None):
    """Only parse complete, single-valued ID fields. No MIME decoding."""
    if not raw.endswith(b"\r\n\r\n"):
        return {}
    result = {}
    for field in raw[:-4].split(b"\r\n"):
        key, _, value = field.partition(b":")
        key = key.lower()
        if key not in required or key in result or not value.isascii():
            return {}
        identifier = value.strip(b" \t").decode("ascii")
        if own is not None and key == b"message-id":
            if identifier != own:
                return {}
        elif not valid_identifier(identifier):
            return {}
        result[key] = identifier
    return result if result.keys() == required else {}


def reply_link(client, profile, item, parts):
    folder, validity, uid, since, before = parts
    if examine(client, folder) != validity or candidates(
        client, uid, uid, since, before
    ) != [uid]:
        return "unverified"
    maximum = min(profile["policy"].get("max_message_bytes", HISTORY_MAX), HISTORY_MAX)
    raw, size, _ = peek(client, uid, "HEADER.FIELDS (MESSAGE-ID)", min(1024, maximum))
    if not len(raw) <= size <= maximum:
        return "unverified"
    parent = link_fields(raw, {b"message-id"}).get(b"message-id")
    if not parent or not unique_parent(client, parent, uid, since, before, strict=True):
        return "unverified"
    reply = draft_headers(
        client, profile, item, "HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO)", strict=True
    )
    if reply is None:
        return "unverified"
    fields = link_fields(
        reply, {b"message-id", b"in-reply-to"}, own=message_id(profile, item.nonce)
    )
    if not fields:
        return "unverified"
    return "match" if fields[b"in-reply-to"] == parent else "mismatch"


def verify(profile, name, path):
    data, parts = request(profile, name, path, create=True)
    item = operations.lookup(
        data["key"], operations.account_scope(profile, name), fingerprint(data)
    )
    result = {"state": item.state if item else "not_found", "link": "unverified"}
    if item and item.state in {"saved", "unknown"}:
        require(account(name, "imap") == profile, "Профиль изменён.")
        with open_imap(profile) as client:
            authenticate(
                client,
                profile,
                credential_error=Problem("Проверьте запись Windows для IMAP.", 3),
            )
            result["link"] = reply_link(client, profile, item, parts)
    return result


def status(profile, name, path, check):
    require(can_draft(profile), "Проверка черновика запрещена профилем.")
    data = read_json(path)
    require(set(data) == {"key"})
    validate_key(data)
    item = operations.lookup(data["key"], operations.account_scope(profile, name))
    result = {"state": item.state if item else "not_found"}
    if check and item:
        with mailbox(profile) as client:
            result["observation"] = (
                "match" if observe(client, profile, item) else "unverified"
            )
    return result


CHECK_ERRORS = {
    "profile": (2, "Проверьте профиль и настройки IMAP."),
    "forbidden": (2, "Профиль не разрешает работу с серверными черновиками."),
    "credential": (3, "Проверьте запись Windows для IMAP."),
    "connection": (4, "Проверьте соединение и TLS."),
    "login": (4, "Не удалось войти по IMAP. Проверьте параметры входа."),
    "unverified": (4, "Сервер не подтвердил назначение папки черновиков."),
    "unavailable": (4, "Сервер не разрешил проверить или открыть папку."),
    "uidvalidity": (4, "Не удалось подтвердить UIDVALIDITY."),
    "protocol": (4, "Не удалось проверить ответ IMAP."),
    "interrupted": (130, "Проверка прервана."),
    "internal": (1, "Ошибка диагностики. Проверьте версию клиента."),
}


class CheckError(Problem):
    def __init__(self, reason):
        code, message = CHECK_ERRORS[reason]
        super().__init__(message, code)
        self.reason = reason


def check_folder(client, name):
    status, data = list_target(client, name)
    if status == "NO" or (status == "OK" and data in ([], [None])):
        raise CheckError("unavailable")
    if status != "OK" or not isinstance(data, list):
        raise CheckError("protocol")
    try:
        verify_role(name, data)
    except Problem:
        raise CheckError("unverified") from None
    status, count = select_readonly(client, name)
    if status == "NO":
        raise CheckError("unavailable")
    if (
        status != "OK"
        or not isinstance(count, list)
        or len(count) != 1
        or not isinstance(count[0], bytes)
        or not re.fullmatch(rb"0|[1-9][0-9]{0,9}", count[0])
        or int(count[0]) > MAX_UID
    ):
        raise CheckError("protocol")
    try:
        number(client, "UIDVALIDITY")
    except Problem:
        raise CheckError("uidvalidity") from None


def check(name):
    """Probe the exact destination. Never inspect a message or attempt a write."""
    try:
        profile = account(name, "imap")
        if not can_draft(profile):
            raise CheckError("forbidden")
        with open_imap(profile) as client:
            try:
                authenticate(client, profile, credential_error=CheckError("credential"))
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                raise CheckError("login") from None
            except CheckError:
                raise
            except Problem:
                raise CheckError("login") from None
            check_folder(client, profile["policy"]["draft_folder"])
        return {
            "connected": True,
            "draft_folder_verified": True,
            "append_checked": False,
        }
    except CheckError:
        raise
    except Problem:
        reason = "profile"
    except (OSError, imaplib.IMAP4.abort):
        reason = "connection"
    except (imaplib.IMAP4.error, ValueError, TypeError):
        reason = "protocol"
    except KeyboardInterrupt:
        reason = "interrupted"
    except Exception:
        reason = "internal"
    raise CheckError(reason) from None
