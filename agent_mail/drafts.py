"""Server-side reply drafts, separate from SMTP and queue receipts."""

import re
from .history import examine, expect
from .inbox import checked
from .settings import can_draft, require


def destination(client, profile):
    require(can_draft(profile), "Запись черновика запрещена профилем.")
    name = profile["policy"]["draft_folder"]
    data = checked(client.list('""', f'"{name}"'))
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
    return examine(client, name)
