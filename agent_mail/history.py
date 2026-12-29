"""Bounded read-only history. References are locators, never authorizations."""

from collections import Counter
import imaplib
import time
from contextlib import contextmanager, suppress
import unicodedata
from .inbox import (
    mailbox,
    open_imap,
    authenticate,
    checked,
    MONTHS,
    matches,
    sender_address,
    parse_headers,
    decode_display_words,
    only_display_defects,
)
from email import policy
from email.errors import MessageError
from email.parser import BytesParser
import hashlib
import json
import re
from datetime import date, timedelta

from .settings import (
    address,
    label,
    Problem,
    require,
    can_history,
    read_json,
    authorize_read,
)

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


class Interrupted(Problem):
    def __init__(self, cursor):
        super().__init__("Поиск прерван. Можно продолжить с указанной позиции.", 4)
        self.cursor = cursor


@contextmanager
def session(profile, out, key="messages", *, checkpoint=None):
    try:
        with mailbox(profile) as client:
            yield client
    except (OSError, imaplib.IMAP4.error, Problem) as exc:
        if checkpoint and isinstance(exc, (OSError, imaplib.IMAP4.abort)):
            if checkpoint.get("complete"):
                # The page, including its next position, was finalized before LOGOUT.
                out["errors"].append(
                    "Страница обработана. Связь прервалась при закрытии сеанса."
                )
                return
            if (
                not out[key]
                and not out["errors"]
                and not any(out.get("diagnostics", {}).values())
            ):
                raise Interrupted(checkpoint["cursor"]) from None
            out.update(cursor=checkpoint["cursor"], more=True)
            out["errors"].append("Поиск прерван. Продолжение только по явной команде.")
            return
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


WINDOW = 32
SERVER_WINDOW = 8192
HEADER_LIMIT = 16384
HISTORY_MAX = 2 << 20


def expect(ok):
    if not ok:
        raise Problem("Не удалось проверить результат IMAP. Повторите поиск.", 4)


def number(client, key):
    _, data = client.response(key)
    expect(
        data
        and len(data) == 1
        and isinstance(data[0], bytes)
        and re.fullmatch(rb"[1-9][0-9]{0,9}", data[0])
        and int(data[0]) <= MAX_UID
    )
    return int(data[0])


def select_readonly(client, folder):
    return client.select(f'"{folder}"', readonly=True)


def examine(client, folder):
    checked(select_readonly(client, folder))
    return number(client, "UIDVALIDITY")


def candidates(
    client, low, high, since, before, *, sender=None, recipient=None, include_cc=False
):
    def day(d):
        return f"{d.day:02}-{MONTHS[d.month - 1]}-{d.year:04}"

    if low > high:
        return []
    # Only ASCII addresses accepted by settings.address reach this boundary.
    extra = ("FROM", f'"{sender}"') if sender is not None else ()
    if recipient is not None:
        token = f'"{recipient}"'
        extra = ("OR", "TO", token, "CC", token) if include_cc else ("TO", token)
    cap = min(high - low + 1, SERVER_WINDOW if extra else WINDOW)
    data = checked(
        client.uid(
            "search",
            None,
            "UID",
            f"{low}:{high}",
            "UNDELETED",
            "SINCE",
            day(since),
            "BEFORE",
            day(before),
            *extra,
        )
    )
    expect(
        len(data) == 1
        and isinstance(data[0], bytes)
        and len(data[0]) <= cap * 11
        and (not extra or not data[0] or re.fullmatch(rb"[0-9]+(?: [0-9]+)*", data[0]))
    )
    tokens = data[0].split()
    expect(
        len(tokens) <= cap
        and len(set(tokens)) == len(tokens)
        and all(
            re.fullmatch(rb"[1-9][0-9]{0,9}", s) and low <= int(s) <= high
            for s in tokens
        )
    )
    return sorted(map(int, tokens), reverse=True)


class Skipped(Problem):
    """Message exceeds limits or cannot be decoded."""

    def __init__(self, reason):
        super().__init__("Письмо недоступно в пределах ограничений.", 4)
        self.reason = reason


def peek(client, uid, section, limit, *, draft=False):
    fields = f"(UID FLAGS RFC822.SIZE BODY.PEEK[{section}]<0.{limit + 1}>)"
    data = checked(client.uid("fetch", str(uid), fields))
    expect(
        len(data) == 2
        and isinstance(data[0], tuple)
        and len(data[0]) == 2
        and isinstance(data[1], bytes)
    )
    prefix, raw = data[0]
    expect(isinstance(prefix, bytes) and isinstance(raw, bytes))
    meta = prefix + b" " + data[1]

    def field(pattern):
        found = re.findall(pattern, meta, re.I)
        expect(len(found) == 1)
        return found[0]

    expect(field(rb"\bUID\s+([0-9]+)\b") == str(uid).encode())
    flags = field(rb"\bFLAGS\s+\(([^)]*)\)").lower().split()
    if draft and (b"\\draft" not in flags or b"\\deleted" in flags):
        return None
    expect(b"\\deleted" not in flags)
    size = field(rb"\bRFC822\.SIZE\s+([0-9]{1,12})\b")
    if len(raw) > limit:
        raise Skipped("headers_too_large" if section else "message_too_large")
    expect(section or len(raw) == int(size))
    return raw, int(size), b"\\seen" in flags


class RecipientError(Skipped):
    def __init__(self, detail):
        super().__init__("invalid_recipient")
        self.detail = detail


def confirmed_recipient(item, box):
    """Only the explicit mailbox can match. A label may repeat it verbatim."""
    display = box.addresses[0].display_name
    if (
        display.count("@") != 1
        or len(box.groups) != 1
        or box.groups[0].display_name is not None
    ):
        raise RecipientError("encoded_multiple")
    if "@" not in item:
        raise RecipientError("encoded_no_literal")
    parts = re.fullmatch(r"([^<>]+?)[ \t]+<([^<>\s]+)>", item)
    if not parts or parts[2] != box.addresses[0].addr_spec:
        raise RecipientError("encoded_unframed")
    try:
        addr = address(parts[2])
    except Problem:
        raise RecipientError("address_policy") from None
    wrapped = parts[1].startswith('"') and parts[1].endswith('"')
    if box.defects and (not wrapped or not only_display_defects(box.defects)):
        raise RecipientError("encoded_name")
    try:
        independent = decode_display_words(parts[1][1:-1] if wrapped else parts[1])
    except (Problem, ValueError, TypeError):
        raise RecipientError("encoded_name") from None
    if (
        independent != display
        or not display.isprintable()
        or "\ufffd" in display
        or "=?" in display
    ):
        raise RecipientError("encoded_name")

    # There is exactly one @ and one independently verified literal mailbox.
    # Parentheses delimit the entire repeat even inside a longer display label.
    if re.search(re.escape(f"({addr})"), display, re.ASCII | re.IGNORECASE):
        return addr

    # Without these delimiters only allow the strict trailing form.
    text = display.strip(" ")
    for left, right in (("<", ">"), ("'", "'"), ('"', '"'), ("", "")):
        length = len(addr) + len(left) + len(right)
        tail = text[-length:]
        if not tail.isascii() or tail.lower() != left + addr.lower() + right:
            continue
        prefix = text[:-length]
        if not prefix or (
            prefix.endswith(" ") and all(c.isalnum() or c in " .-'" for c in prefix)
        ):
            return addr
    raise RecipientError("encoded_at")


def recipient_address(item):
    if not item:
        raise RecipientError("empty_item")
    if len(item) > 2048:
        raise RecipientError("item_limit")
    single = parse_headers(b"From: " + item.encode("ascii") + b"\r\n\r\n")
    candidate = sender_address(single)
    if candidate:
        try:
            return address(candidate)
        except Problem:
            raise RecipientError("address_policy") from None
    # Never use the display name for matching, even if it looks like an address.
    if item.count("@") > 1:
        duplicate = re.fullmatch(r'"?([^"\s<>]+@[^"\s<>]+)"?[ \t]+<([^<>\s]+)>', item)
        if duplicate and duplicate[1].casefold() == duplicate[2].casefold():
            raise RecipientError("repeated_address")
        raise RecipientError("multiple_at")
    if "=?" in item:
        box = single["From"]
        if len(box.addresses) == 1:
            display = box.addresses[0].display_name
            if "@" in display:
                return confirmed_recipient(item, box)
            if item.startswith('"'):
                raise RecipientError("encoded_quoted")
            if "\ufffd" in display:
                raise RecipientError("encoded_charset")
        raise RecipientError("encoded_name")
    if "<" in item and ">" in item:
        raise RecipientError("name_syntax")
    raise RecipientError("mailbox")


def recipient_contains(msg, field, target):
    """Validate the entire requested field, even after a match."""
    values = [v for k, v in msg.raw_items() if k.lower() == field]
    if not values:
        return False
    if len(values) != 1:
        raise RecipientError("duplicate_field")
    try:
        value = re.sub(r"\r\n(?=[ \t])", "", values[0])
        if not value.isascii():
            try:
                value.encode("ascii", "surrogateescape").decode("utf-8")
            except UnicodeError:
                raise RecipientError("invalid_bytes") from None
            raise RecipientError("direct_utf8")
        if re.search(r"[\x00-\x08\x0a-\x1f\x7f]", value):
            raise RecipientError("control")
        if "\\" in value:
            raise RecipientError("escape")
        start = 0
        quoted = False
        found = False
        count = 0
        for i, char in enumerate(value + ","):
            if char == '"':
                quoted = not quoted
            elif not quoted:
                if char in ":;":
                    raise RecipientError("group_syntax")
                if char in "()":
                    raise RecipientError("comment")
                if char == ",":
                    count += 1
                    if count > 100:
                        raise RecipientError("list_limit")
                    item = value[start:i].strip(" \t")
                    candidate = recipient_address(item)
                    if candidate.casefold() == target.casefold():
                        found = True
                    start = i + 1
        if quoted:
            raise RecipientError("unclosed_quote")
        return found
    except RecipientError:
        raise
    except (
        Problem,
        ValueError,
        TypeError,
        AttributeError,
        LookupError,
        RecursionError,
        IndexError,
        MessageError,
    ):
        raise RecipientError("mailbox") from None


def metadata(
    client,
    profile,
    name,
    parts,
    *,
    large_headers=False,
    recipient=None,
    include_cc=False,
):
    extra = " TO CC" if include_cc else " TO" if recipient else ""
    folder, validity, uid, since, before = parts
    head, size, seen = peek(
        client,
        uid,
        f"HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO{extra})",
        HEADER_LIMIT,
    )
    maximum = profile["policy"].get("max_message_bytes", 50 << 20)
    if size == 0:
        raise Skipped("invalid_size")
    if size > maximum or (
        size > HISTORY_MAX
        and not (large_headers and profile["policy"].get("allow_large_headers"))
    ):
        raise Skipped("message_too_large")
    expect(head.endswith(b"\r\n\r\n") or head == b"\r\n")
    try:
        msg = parse_headers(head)
        sender = sender_address(msg)
        row = {
            "id": reference(profile, name, *parts),
            "folder": folder,
            "from": sender,
            "subject": str(msg.get("Subject", "")),
            "date": str(msg.get("Date", "")),
            "size": size,
            "seen": seen,
        }
        if size > HISTORY_MAX:
            row["headers_only"] = True
        return row, msg
    except (
        ValueError,
        TypeError,
        AttributeError,
        LookupError,
        RecursionError,
        IndexError,
        MessageError,
    ):
        raise Skipped("header_parse_error") from None


def slices(since, before):
    # Newest interval first. Use ordinal arithmetic near date.min.
    result = []
    while before > since:
        start = date.fromordinal(max(since.toordinal(), before.toordinal() - 366))
        result.append((start, before))
        before = start
    return result


def position(profile, name, folder, filters, validity, top, index, high, started):
    fields = f"{validity}.{top}.{index}.{high}.{started}"
    digest = scope(profile, name, "c2", fields, [folder, filters])
    return f"c2.{fields}.{digest}"


def restore_position(profile, name, folder, filters, cursor, count):
    require(
        len(cursor) <= 130
        and re.fullmatch(r"c2\.(?:[0-9]{1,10}\.){5}[a-f0-9]{64}", cursor)
    )
    validity, top, index, high, started = map(int, cursor.split(".")[1:6])
    require(
        0 <= int(time.time()) - started < 86400, "Позиция истекла. Начните новый поиск."
    )
    require(1 <= validity <= MAX_UID and 1 <= high <= top < MAX_UID and index < count)
    require(
        position(profile, name, folder, filters, validity, top, index, high, started)
        == cursor,
        "Позиция устарела. Начните новый поиск.",
    )
    return validity, top, index, high, started


SKIP_REASONS = (
    "message_too_large",
    "headers_too_large",
    "invalid_size",
    "header_parse_error",
    "missing_from",
    "invalid_from",
    "missing_recipient",
    "invalid_recipient",
)


def classify(rule, row, headers, recipient, include_cc):
    if not matches(rule, row["from"], row["subject"]):
        if not matches({"subject": rule.get("subject", "")}, "", row["subject"]):
            return "different_subject"
        if row["from"]:
            return "different_from"
        return "invalid_from" if "From" in headers else "missing_from"
    if recipient:
        direct = recipient_contains(headers, "to", recipient)
        copy = include_cc and recipient_contains(headers, "cc", recipient)
        if not (direct or copy):
            present = "to" in headers or (include_cc and "cc" in headers)
            return "different_recipient" if present else "missing_recipient"
        row["matched_recipient"] = (
            "both" if direct and copy else "to" if direct else "cc"
        )
    return "matched"


@contextmanager
def summary_session(profile):
    # IMAP4.__exit__ suppresses OSError and ignores the logout status.
    # Close locally after a failure, never send a second LOGOUT.
    client = open_imap(profile)
    try:
        authenticate(client, profile)
        yield client
        status, _ = client.logout()
    except BaseException:
        with suppress(OSError, imaplib.IMAP4.error):
            client.shutdown()
        raise
    expect(status == "BYE")


def summary(profile, name, path, *, pages, fast_from, fast_to, **options):
    request = read_json(path)
    require("cursor" not in request, "Для сводки не передавайте cursor.")
    tally = Counter()
    try:
        for _ in range(pages):
            page = _search_page(
                profile,
                name,
                request.copy(),
                tally=tally,
                fast_from=fast_from,
                fast_to=fast_to,
                **options,
            )
            if not page["more"]:
                stop = "end"
                break
            # Keep calculated dates stable across midnight. No cursor crosses stdout.
            request.update(
                since=page["since"], before=page["before"], cursor=page["cursor"]
            )
        else:
            stop = "budget"
    except Exception:
        # Even a malformed protocol response (e.g. non-ASCII CAPABILITY)
        # must preserve prior counts. Before any result keep the CLI error code.
        if not tally:
            raise
        stop = "failure"
    # Never serialize the page or derive output keys from mail or exceptions.
    reasons = {k: tally[k] for k in SKIP_REASONS if tally[k]}
    return {
        "pages": tally["pages"],
        "matched": tally["matched"],
        "different": sum(
            tally[key]
            for key in ("different_subject", "different_from", "different_recipient")
        ),
        "skipped": sum(reasons.values()),
        "reasons": reasons,
        "stop": stop,
        "server_filter": fast_from or fast_to,
    }


def search(profile, name, path, **options):
    return _search_page(profile, name, path, **options)


def _search_page(
    profile,
    name,
    source,
    *,
    tally=None,
    diagnostics=False,
    fast_from=False,
    fast_to=False,
    long_period=False,
    large_headers=False,
    resumable=False,
):
    names = authorized_folders(profile)
    require(
        not large_headers or profile["policy"].get("allow_large_headers"),
        "Профиль не разрешает заголовки крупных писем.",
    )
    obj = read_json(source) if tally is None else source
    require(
        set(obj)
        <= {
            "folder",
            "since",
            "before",
            "limit",
            "from",
            "subject",
            "cursor",
            "to",
            "include_cc",
        }
    )
    require("cursor" not in obj or obj["cursor"])
    recipient = address(obj.pop("to")) if "to" in obj else None
    require("include_cc" not in obj or recipient, "Для include_cc нужен to.")
    include_cc = obj.pop("include_cc", False)
    require(isinstance(include_cc, bool))
    cursor = obj.pop("cursor", "")
    require(isinstance(cursor, str))
    require(
        not resumable or ("since" in obj and "before" in obj),
        "Для --resumable нужны since и before.",
    )
    limits = profile["policy"]
    obj.setdefault("limit", min(20, limits.get("limit", 100)))
    explicit = "since" in obj
    require(
        not long_period or (explicit and "before" in obj),
        "Для --long-period нужны since и before.",
    )
    if "before" not in obj:
        obj["before"] = str(
            min(limits.get("before", date.max), date.today() + timedelta(days=1))
        )
    config = authorize_read(profile, obj, False)
    folder = config["folder"]
    require(folder in names and config["limit"] <= WINDOW)
    before = config["before"]
    since = (
        config["since"]
        if explicit
        else max(
            config.get("since", date.min),
            date.fromordinal(max(1, before.toordinal() - 30)),
        )
    )
    require(
        (before - since).days <= (3660 if long_period else 366),
        "Слишком длинный период. До 366 дней или до 3660 с --long-period.",
    )
    require(since < before, "Проверьте границы периода.")
    intervals = slices(since, before)
    for start, end in intervals:
        period(profile, start, end)
    rule = config["filters"][0]
    require(
        not diagnostics or "from" in rule or recipient,
        "Для --diagnostics нужен фильтр from или to.",
    )
    filters = [rule, config["limit"]]
    if recipient:
        filters.append(["to", recipient, include_cc])
    if fast_from:
        require("from" in rule, "Для --fast-from нужен точный from.")
        filters.append("fast-from")
    if fast_to:
        require(
            recipient and not fast_from,
            "Для --fast-to нужен to и отключённый --fast-from.",
        )
        filters.append("fast-to")
    fast = fast_from or fast_to
    if large_headers:
        filters.append("large-headers")
    part = 0
    paged = long_period or resumable or tally is not None
    if paged:
        filters.extend(
            ["paged", long_period, resumable, diagnostics, str(since), str(before)]
        )
        started = int(time.time())
        if cursor:
            previous, top, part, high, started = restore_position(
                profile, name, folder, filters, cursor, len(intervals)
            )
    elif cursor:
        saved = resolve(profile, name, cursor, filters)
        require((saved[0], saved[3], saved[4]) == (folder, since, before))
    out = {
        "messages": [],
        "errors": [],
        "cursor": None,
        "more": False,
        "since": str(since),
        "before": str(before),
    }
    since, before = intervals[part]
    if long_period:
        out["interval"] = {"since": str(since), "before": str(before)}
    if fast_from:
        out["selection"] = "server_from"
    if fast_to:
        out["selection"] = "server_to_cc" if include_cc else "server_to"
    if diagnostics:
        counts = {"missing_from": 0, "invalid_from": 0, "different_from": 0}
        if "from" not in rule:
            counts = {}
        if recipient:
            counts.update(
                missing_recipient=0, invalid_recipient=0, different_recipient=0
            )
        out["diagnostics"] = counts
    checkpoint = {}
    # Ordinary search may expose a resumable partial page. Summary must stop on any session failure.
    transport = (
        summary_session(profile)
        if tally is not None
        else session(profile, out, checkpoint=checkpoint)
    )
    page_matches = 0
    with transport as client:
        validity = examine(client, folder)
        if cursor and paged:
            check_validity(validity, previous)
            expect(top < number(client, "UIDNEXT"))
        elif cursor:
            check_validity(validity, saved[1])
            high = saved[2]
        else:
            top = high = number(client, "UIDNEXT") - 1

        def page_cursor(number):
            return position(
                profile, name, folder, filters, validity, top, part, number, started
            )

        if resumable and high:
            checkpoint["cursor"] = page_cursor(high)
        width = SERVER_WINDOW if fast else WINDOW
        low = max(1, high - width + 1)
        remaining = low - 1
        batch = candidates(
            client,
            low,
            high,
            since,
            before,
            sender=rule["from"] if fast_from else None,
            recipient=recipient if fast_to else None,
            include_cc=include_cc,
        )
        if fast and batch:
            check_validity(examine(client, folder), validity)
        for index, uid in enumerate(batch):
            if index >= WINDOW or page_matches >= config["limit"]:
                remaining = uid
                break
            if resumable:
                checkpoint["cursor"] = page_cursor(uid)
            try:
                if fast:
                    # Recheck dates and flags independently of the address index.
                    expect(candidates(client, uid, uid, since, before) == [uid])
                row, headers = metadata(
                    client,
                    profile,
                    name,
                    (folder, validity, uid, since, before),
                    large_headers=large_headers,
                    recipient=recipient,
                    include_cc=include_cc,
                )
                outcome = classify(rule, row, headers, recipient, include_cc)
                if tally is not None:
                    tally[outcome] += 1
                if outcome == "matched":
                    page_matches += 1
                    if tally is None:
                        out["messages"].append(row)
                elif diagnostics and outcome != "different_subject":
                    counts[outcome] += 1
            except Skipped as exc:
                if tally is not None:
                    expect(exc.reason in SKIP_REASONS)
                    tally[exc.reason] += 1
                    continue
                if diagnostics:
                    counts[exc.reason] = counts.get(exc.reason, 0) + 1
                    if isinstance(exc, RecipientError):
                        details = out.setdefault("recipient_errors", {})
                        details[exc.detail] = details.get(exc.detail, 0) + 1
                out["errors"].append("Не удалось проверить письмо в пределах лимитов.")
        if paged:
            if not remaining and part + 1 < len(intervals):
                part += 1
                remaining = top
            if remaining:
                out["more"] = True
                out["cursor"] = page_cursor(remaining)
        elif remaining:
            out["more"] = True
            out["cursor"] = reference(
                profile, name, folder, validity, remaining, since, before, filters
            )
        if resumable:
            checkpoint["complete"] = True
        if tally is not None:
            tally["pages"] += 1
    return out


TEXT_LIMIT = 16384


def plain(part, depth=0):
    """Only the main text/plain branch, never adjacent files or forwarded mail."""
    if depth > 16 or part.defects:
        raise ValueError
    for field in ("Content-Disposition", "Content-Type", "Content-Transfer-Encoding"):
        values = part.get_all(field, [])
        if len(values) > 1 or (values and values[0].defects):
            raise ValueError
    encoding = str(part.get("Content-Transfer-Encoding", "7bit")).strip().lower()
    if encoding not in ("7bit", "8bit", "binary", "base64", "quoted-printable"):
        raise ValueError
    if part.get_filename() is not None or part.get_content_disposition() not in (
        None,
        "inline",
    ):
        return None
    content = part.get_content_type()
    if content == "text/plain":
        body = part.get_content(errors="strict")
        if part.defects or not isinstance(body, str):
            raise ValueError
        return body
    if content in ("multipart/alternative", "multipart/mixed"):
        for child in part.iter_parts():
            body = plain(child, depth + 1)
            if body is not None or content == "multipart/mixed":
                return body
    return None


def read_text(client, uid, row):
    raw, size, _ = peek(client, uid, "", row["size"])
    expect(size == row["size"])
    try:
        text = plain(BytesParser(policy=policy.default).parsebytes(raw))
    except (
        ValueError,
        TypeError,
        AttributeError,
        LookupError,
        RecursionError,
        IndexError,
        KeyError,
        MessageError,
    ):
        raise Problem("Не удалось разобрать текст письма.", 4) from None
    row.update(
        body=(text or "")[:TEXT_LIMIT],
        text_available=text is not None,
        truncated=len(text or "") > TEXT_LIMIT,
    )


def selected_metadata(client, profile, name, parts):
    folder, validity, uid, since, before = parts
    check_validity(examine(client, folder), validity)
    expect(candidates(client, uid, uid, since, before) == [uid])
    return metadata(client, profile, name, parts)


def selected(client, profile, name, parts):
    uid = parts[2]
    row, head = selected_metadata(client, profile, name, parts)
    read_text(client, uid, row)
    return row, head


def get(profile, name, value):
    authorized_folders(profile)
    parts = resolve(profile, name, value)
    with mailbox(profile) as client:
        row, _ = selected(client, profile, name, parts)
    return {"message": row}


THREAD_WINDOW = 8
THREAD_BYTES = 4 << 20
ID_PATTERN = re.compile(r"<[A-Za-z0-9._+%-]{1,128}@[A-Za-z0-9.-]{1,128}>")


def links(head):
    # Parse a bounded conservative subset. Never put header values in IMAP.
    def ids(field):
        values = [v for k, v in head.raw_items() if k.lower() == field]
        if len(values) != 1:
            return []
        words = values[0].split()
        if len(words) > 50 or not all(ID_PATTERN.fullmatch(w) for w in words):
            return []
        return words

    own = ids("message-id")
    parents = ids("in-reply-to") + ids("references")
    return (own[0] if len(own) == 1 else None), parents


def connected(nodes):
    # Only unique visible Message-IDs can join two nodes.
    counts = Counter(key for _, key, _ in nodes)
    visible = {
        key: i for i, (_, key, _) in enumerate(nodes) if key and counts[key] == 1
    }
    edges = [set() for _ in nodes]
    for i, (_, key, parents) in enumerate(nodes):
        if key in visible:
            for parent in parents:
                if parent in visible:
                    j = visible[parent]
                    edges[i].add(j)
                    edges[j].add(i)
    queue = [0]
    seen = {0}
    for i in queue:
        for j in sorted(edges[i] - seen):
            seen.add(j)
            queue.append(j)
    return queue[1:]


def thread(profile, name, value):
    names = authorized_folders(profile)
    root = resolve(profile, name, value)
    folder, validity, uid, since, before = root
    out = {"messages": [], "errors": [], "bounded": True, "truncated": False}
    limit = min(10, profile["policy"].get("limit", 10))
    with session(profile, out) as client:
        first, head = selected(client, profile, name, root)
        out["messages"].append(first)
        nodes = [(root, *links(head))]
        total = first["size"]
        for current in names:
            version = examine(client, current)
            if current == folder:
                check_validity(version, validity)
            last = number(client, "UIDNEXT") - 1
            high = min(last, uid + THREAD_WINDOW // 2) if current == folder else last
            low = max(1, high - THREAD_WINDOW + 1)
            for other in candidates(client, low, high, since, before):
                parts = (current, version, other, since, before)
                if parts == root:
                    continue
                try:
                    _, header = metadata(client, profile, name, parts)
                except Skipped:
                    # No indication of unrelated messages outside policy.
                    continue
                nodes.append((parts, *links(header)))
        for index in connected(nodes):
            if len(out["messages"]) >= limit:
                out["truncated"] = True
                break
            parts, key, parents = nodes[index]
            current, version, other, _, _ = parts
            check_validity(examine(client, current), version)
            expect(candidates(client, other, other, since, before) == [other])
            row, header = metadata(client, profile, name, parts)
            expect(links(header) == (key, parents))
            if total + row["size"] > THREAD_BYTES:
                out["truncated"] = True
                break
            read_text(client, other, row)
            total += row["size"]
            out["messages"].append(row)
    return out
