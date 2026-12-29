"""Mixed folder on the actual IMAP parser, using memory streams only."""

import io
import unittest
from email.parser import BytesParser
import test_create
import test_verify_wire
import test_sender

PERIOD = b" UNDELETED SINCE 01-Jan-2026 BEFORE 10-Jan-2026"
QUERY = {
    "from": test_sender.USER,
    "subject": "release",
    "since": "2026-01-01",
    "before": "2026-01-10",
}


class MixedWire(test_create.AppendWire):
    def __init__(self, scenario):
        self.scenario = scenario
        self.fetched = []
        super().__init__("ok")

    def send(self, data):
        if self.pending:
            return super().send(data)
        tag, cmd = data.rstrip().split(b" ", 1)
        if cmd == b'EXAMINE "INBOX"':
            validity = 322 if self.scenario == "changed" else 321
            payload = (
                b"* 7 EXISTS\r\n* OK [UIDVALIDITY %d] v\r\n* OK [UIDNEXT 8] n\r\n"
                % validity
            )
        elif cmd.startswith(b"UID SEARCH UID "):
            # UID 1 and 2 are outside the period. Never fetch them.
            if cmd == b"UID SEARCH UID 1:7" + PERIOD:
                payload = b"* SEARCH 3 4 5 6 7\r\n"
            elif cmd == b"UID SEARCH UID 7:7" + PERIOD:
                payload = b"* SEARCH 7\r\n"
            else:
                raise AssertionError("Unexpected search bounds")
        elif cmd.startswith(b"UID FETCH "):
            uid = int(cmd.split()[2])
            sender = test_sender.QUOTED
            if uid == 4 and self.scenario != "two":
                sender = "other@example.org"
            if uid == 5:
                sender = "Group: user@example.org;"
            if uid == 7 and self.scenario == "zero":
                sender = ""
            subject = (
                "other"
                if uid in (3, 6) or (uid == 5 and self.scenario == "clean")
                else "release"
            )
            mid = "stub" if uid == 7 else str(uid)
            hdr = f"From: {sender}\r\nSubject: {subject}\r\nMessage-ID: <{mid}@example.org>\r\n\r\n".encode()
            full = hdr + b"Mail text\r\n"
            section = (
                b"HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO)"
            )
            header = b"UID FETCH %d (UID FLAGS RFC822.SIZE BODY.PEEK[%s]<0.16385>)" % (
                uid,
                section,
            )
            body = b"UID FETCH 7 (UID FLAGS RFC822.SIZE BODY.PEEK[]<0.%d>)" % (
                len(full) + 1
            )
            if self.scenario == "reply" and uid == 7 and cmd == body:
                section = b""
            elif uid not in range(3, 8) or cmd != header:
                raise AssertionError("Unexpected FETCH")
            self.fetched.append((uid, bool(section)))
            if self.scenario == "refuse":
                self.stream = io.BytesIO(tag + b" NO sensitive\r\n")
                return
            literal = hdr if section else full
            size = 3 << 20 if uid == 6 and self.scenario == "large" else len(full)
            payload = (
                b"* 1 FETCH (UID %d FLAGS (\\Seen) RFC822.SIZE %d BODY[%s]<0> {%d}\r\n"
                % (uid, size, section, len(literal))
                + literal
                + b")\r\n"
            )
        else:
            return super().send(data)
        self.stream = io.BytesIO(payload + tag + b" OK done\r\n")


class MixedTest(unittest.TestCase):
    use_profile = test_create.CreateTest.use_profile
    call = test_create.CreateTest.call
    enabled = test_create.CreateTest.enabled
    draft = test_create.CreateTest.draft
    create = test_create.CreateTest.create
    sample = test_create.CreateTest.sample
    message = staticmethod(test_create.CreateTest.message)
    command = test_create.CreateTest.command

    def setUp(self):
        test_create.CreateTest.setUp(self)
        self.data = self.sample()
        self.sessions = []

        def connect(*args, **kwargs):
            wire = MixedWire(self.scenario)
            self.sessions.append(wire)
            return wire

        self.imap.side_effect = connect

    def tearDown(self):
        self.smtp.assert_not_called()

    def find(self, scenario="one", expected=0, **changes):
        self.scenario = scenario
        result = self.call(
            "search",
            "--diagnostics",
            "--config",
            "-",
            data=QUERY | changes,
            expected=expected,
        )
        self.assertTrue(all(header for _, header in self.sessions[-1].fetched))
        self.assertFalse(any(w.received for w in self.sessions))
        return result

    def test_reject_unexpected_fetch(self):
        wire = MixedWire("one")
        for part in (
            b"TEXT",
            b"1",
            b"",
            b"HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO)]<0.16385> BODY.PEEK[",
        ):
            with self.assertRaisesRegex(AssertionError, "Unexpected FETCH"):
                wire.send(
                    b"T UID FETCH 7 (UID FLAGS RFC822.SIZE BODY.PEEK["
                    + part
                    + b"]<0.16385>)\r\n"
                )
        self.assertFalse(wire.fetched)

    def test_partial(self):
        for scenario, count in (("zero", 0), ("one", 1), ("two", 2)):
            result = self.find(scenario)
            self.assertEqual(len(result["messages"]), count)
            self.assertEqual(
                result["diagnostics"],
                {
                    "missing_from": 0,
                    "invalid_from": 1 + (scenario == "zero"),
                    "different_from": int(scenario != "two"),
                },
            )
            self.assertFalse(result["more"])
        self.assertTrue(self.find("two", limit=1)["more"])
        self.assertTrue(self.find("large", 6)["errors"])
        self.find("refuse", 4)

    def test_changed(self):
        key = self.find()["messages"][0]["id"]
        self.scenario = "changed"
        self.draft("preview", self.data | {"id": key}, expected=4)
        self.assertFalse(self.sessions[-1].fetched)
        self.assertFalse(any(w.received for w in self.sessions))

    def test_one_write(self):
        page = self.find("clean")
        self.assertEqual(page["diagnostics"]["invalid_from"], 0)
        row = page["messages"][0]
        self.assertTrue(row["seen"])
        data = self.data | {"id": row["id"]}
        self.scenario = "reply"
        view = self.draft("preview", data)
        self.assertEqual(view["to"], self.data["to"])
        req = data | {"confirmation": view["confirmation"]}
        self.draft("create", req, expected=2)
        self.assertFalse(any(w.received for w in self.sessions))
        self.assertTrue(self.create(req)["saved"])
        raw = self.sessions[-1].received
        draft = BytesParser().parsebytes(raw)
        self.assertEqual(draft["To"], data["to"])
        self.assertEqual(draft["In-Reply-To"], "<stub@example.org>")
        wire = test_verify_wire.VerifyWire("ok", raw)
        self.imap.side_effect = [wire]
        self.assertEqual(self.draft("verify", req)["link"], "match")
        self.assertEqual(wire.steps[-1], "link")
        self.assertEqual(sum(w.calls.count(b"APPEND") for w in self.sessions), 1)
        self.assertEqual(
            [uid for w in self.sessions for uid, h in w.fetched if not h], [7, 7]
        )
