import base64
import test_contract
import unittest
from datetime import date, timedelta

from agent_mail.history import reference, resolve, check_validity
from agent_mail.settings import Problem, read_policy


class HistoryReferences(unittest.TestCase):
    def test_revalidate(self):
        profile = {
            "imap": {"server": "imap.example.org", "port": 993},
            "account": "user@example.org",
            "policy": read_policy(
                {"allow_history": True, "allowed_read_folders": ["INBOX", "Other"]}
            ),
        }
        parts = ("INBOX", 123, 45, date(2025, 1, 1), date(2025, 1, 15))
        value = reference(profile, "work", *parts)
        self.assertEqual(resolve(profile, "work", value), parts)
        for key in (
            "<bad@example.org>",
            None,
            value + ".",
            value.replace("m1.0", "m1.1"),
            value.replace(".45.", ".46."),
            value.replace(".123.", ".321."),
            value.replace("2025", "2026"),
        ):
            with self.assertRaises(Problem):
                resolve(profile, "work", key)
        with self.assertRaises(Problem):
            resolve(profile, "personal", value)
        with self.assertRaises(Problem):
            check_validity(456, 123)
        for changes in (
            {"account": "other@example.org"},
            {"imap": {"server": "other.example.org", "port": 993}},
        ):
            with self.assertRaises(Problem):
                resolve({**profile, **changes}, "work", value)
        for changes in (
            {"allow_history": False},
            {"since": date(2025, 1, 2)},
            {"before": date(2025, 1, 14)},
            {"limit": 1},
            {"allowed_read_folders": ["Other"]},
        ):
            with self.assertRaises(Problem):
                resolve(
                    {**profile, "policy": {**profile["policy"], **changes}},
                    "work",
                    value,
                )


class HistoryCLI(unittest.TestCase):
    setUp = test_contract.ContractTest.setUp
    use_profile = test_contract.ContractTest.use_profile
    call = test_contract.ContractTest.call

    def tearDown(self):
        # Detect writes even if the caller ignores the mock's result or catches errors.
        for method, args, kwargs in self.session.method_calls:
            self.assertIn(method, {"login", "select", "response", "uid"})
            if method == "select":
                self.assertIs(kwargs.get("readonly"), True)
            if method == "uid":
                self.assertIn(args[0], {"search", "fetch"})
                if args[0] == "fetch":
                    self.assertIn("BODY.PEEK[", args[2])
        self.smtp.assert_not_called()

    def test_allowed_folders_only(self):
        title = "Письма"
        encoded = (
            "&"
            + base64.b64encode(title.encode("utf-16-be"))
            .decode()
            .rstrip("=")
            .replace("/", ",")
            + "-"
        )
        names = ["INBOX", "Team/" + encoded, "A &- B", "hidden", "Team%*"]
        self.use_profile(policy={"allow_history": True, "allowed_read_folders": names})
        examined = []

        def select(name, readonly):
            self.assertTrue(readonly)
            examined.append(name)
            return ("NO" if name == '"hidden"' else "OK"), [b"private"]

        self.session.select.side_effect = select
        rows = self.call("folders")["folders"]
        self.assertEqual(examined, [f'"{n}"' for n in names])
        self.assertEqual(
            [row["name"] for row in rows], ["INBOX", "Team/" + title, "A & B", "Team%*"]
        )
        self.assertEqual(rows[1]["folder"], names[1])
        self.session.list.assert_not_called()
        self.session.uid.assert_not_called()
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())

    def test_invalid_folders(self):
        self.call("folders", expected=2)
        for names in (
            ["foo", "Foo"],
            ['bad"'],
            ["x\\y"],
            ["&"],
            ["&AGE-"],
            ["&AA-"],
            ["&BCQ-&BCQ-"],
            [" INBOX"],
        ):
            self.use_profile(
                policy={"allow_history": True, "allowed_read_folders": names}
            )
            self.call("folders", expected=2)
        self.password.assert_not_called()
        self.imap.assert_not_called()

    def test_disconnect(self):
        self.use_profile(
            policy={"allow_history": True, "allowed_read_folders": ["INBOX", "Other"]}
        )
        self.session.select.side_effect = OSError("private")
        self.call("folders", expected=4)
        self.session.select.side_effect = [("OK", [b"1"]), OSError("private")]
        out = self.call("folders", expected=6)
        self.assertEqual(out["folders"], [{"name": "INBOX", "folder": "INBOX"}])
        self.assertTrue(out["errors"])
        self.assertNotIn("private", str(out))

    def fake(self, items=None, **limits):
        self.use_profile(policy={"allow_history": True, **limits})
        self.items = (
            items
            if items is not None
            else {1: self.message("Первый"), 2: self.message("Отчёт")}
        )
        self.validity = 123
        self.high = max(self.items, default=0)
        self.examined = []
        self.bodies = []
        self.excluded = set()

        def select(name, readonly):
            self.assertTrue(readonly)
            self.examined.append(name)
            return "OK", [b"2"]

        def response(key):
            self.assertIn(key, ("UIDVALIDITY", "UIDNEXT"))
            return key, [
                str(self.validity if key == "UIDVALIDITY" else self.high + 1).encode()
            ]

        self.session.select.side_effect = select
        self.session.response.side_effect = response
        self.session.uid.side_effect = self.transport

    @staticmethod
    def message(subject, body="Текст", extra=""):
        from email.message import EmailMessage
        from email.policy import SMTP

        msg = EmailMessage(policy=SMTP)
        msg["From"] = "user@example.org"
        msg["Subject"] = subject
        if extra:
            for key, value in extra.items():
                msg[key] = value
        msg.set_content(body)
        return msg.as_bytes()

    def transport(self, command, *args):
        if command == "search":
            self.assertEqual(args[:2], (None, "UID"))
            self.assertEqual(args[3:5], ("UNDELETED", "SINCE"))
            self.assertEqual(args[6], "BEFORE")
            lo, hi = map(int, args[2].split(":"))
            self.assertLess(hi - lo, 32)
            return "OK", [
                " ".join(
                    str(i)
                    for i in self.items
                    if lo <= i <= hi and i not in self.excluded
                ).encode()
            ]
        self.assertEqual(command, "fetch")
        uid = int(args[0])
        msg = self.items[uid]
        if isinstance(msg, Exception):
            raise msg
        self.assertIn("BODY.PEEK[", args[1])
        if "HEADER.FIELDS" in args[1]:
            raw = msg.partition(b"\r\n\r\n")[0] + b"\r\n\r\n"
            section = (
                "HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO)"
            )
        else:
            self.bodies.append(uid)
            raw = msg
            section = ""
        flags = "\\Seen" if uid % 2 == 0 else ""
        meta = f"1 (UID {uid} FLAGS ({flags}) RFC822.SIZE {len(msg)} BODY[{section}]<0> {{{len(raw)}}}"
        return "OK", [(meta.encode(), raw), b")"]

    def search(self, expected=0, **data):
        return self.call("search", "--config", "-", data=data, expected=expected)

    def test_zip_history_limit(self):
        from email.message import EmailMessage
        from email.policy import SMTP
        from io import BytesIO
        from zipfile import ZipFile

        buf = BytesIO()
        with ZipFile(buf, "w") as archive:
            archive.writestr("data", b"x" * 1_500_000)
        msg = EmailMessage(policy=SMTP)
        msg.set_content("Report")
        msg.add_attachment(
            buf.getvalue(), maintype="application", subtype="zip", filename="report.zip"
        )
        raw = msg.as_bytes()
        limit = 2 << 20
        self.assertLess(len(raw), limit)
        # Pad the MIME epilogue for byte-exact RFC822.SIZE boundaries.
        padded = raw + b" " * (limit - len(raw))
        msg.add_attachment(
            b"x" * 50_000,
            maintype="application",
            subtype="octet-stream",
            filename="second.bin",
        )
        self.assertGreater(len(msg.as_bytes()), limit)
        self.fake({1: padded[:-1], 2: padded, 3: padded + b" ", 4: msg.as_bytes()})
        page = self.search(expected=6)
        self.assertEqual([r["size"] for r in page["messages"]], [limit, limit - 1])
        self.assertEqual(len(page["errors"]), 2)
        self.assertFalse(self.bodies)
        self.fake({1: raw}, max_message_bytes=2_000_000)
        self.assertGreater(len(raw), 2_000_000)
        self.assertFalse(self.search(expected=6)["messages"])
        self.assertFalse(self.bodies)

    def test_diagnostics(self):
        target = self.message("Report")
        self.fake(
            {
                1: target,
                2: target.replace(b"user@", b"private@"),
                3: target.replace(b"From:", b"Other:"),
                4: target.replace(b"From:", b"From: hidden@example.org\r\nFrom:"),
                5: self.message("Other").replace(b"user@", b"different@"),
                6: target.replace(b"user@", b"excluded@"),
            }
        )
        self.excluded.add(6)
        query = {"from": "user@example.org", "subject": "report"}
        normal = self.search(**query)
        self.assertEqual(
            set(normal), {"messages", "errors", "more", "cursor", "since", "before"}
        )
        self.assertEqual(len(normal["messages"]), 1)
        result = self.call("search", "--config", "-", "--diagnostics", data=query)
        self.assertEqual(
            result.pop("diagnostics"),
            {"different_from": 1, "missing_from": 1, "invalid_from": 1},
        )
        self.assertEqual(normal, result)
        self.assertFalse(self.bodies)
        self.assertNotIn("private", str(result))
        self.imap.reset_mock()
        self.call("search", "--diagnostics", "--config", "-", data={}, expected=2)
        self.imap.assert_not_called()

    def test_diagnostics_page(self):
        self.fake({i: self.message("Report") for i in [1, 2, 3]})
        self.items[2] = self.items[2].replace(b"user@", b"private@")
        query = {"from": "user@example.org", "limit": 1}
        first = self.call("search", "--config", "-", "--diagnostics", data=query)
        self.assertTrue(first["more"])
        self.assertEqual(first["diagnostics"]["different_from"], 0)
        second = self.call(
            "search",
            "--config",
            "-",
            "--diagnostics",
            data=query | {"cursor": first["cursor"]},
        )
        self.assertEqual(second["diagnostics"]["different_from"], 1)
        self.assertFalse(second["more"])
        self.assertFalse(self.bodies)

    def test_search_pages(self):
        self.fake()
        out = self.search(limit=1)
        self.assertTrue(out["more"])
        row = out["messages"][0]
        self.assertTrue(row["seen"])
        self.assertEqual(row["subject"], "Отчёт")
        self.assertNotIn("body", row)
        self.assertFalse(
            self.search(limit=1, cursor=out["cursor"])["messages"][0]["seen"]
        )
        self.imap.reset_mock()
        for change in (
            {"subject": "other"},
            {"limit": 2},
            {"since": "1999-01-01"},
            {"cursor": "bad"},
        ):
            self.search(expected=2, **({"limit": 1, "cursor": out["cursor"]} | change))
        self.imap.assert_not_called()
        self.validity += 1
        self.search(expected=4, limit=1, cursor=out["cursor"])
        self.assertEqual(self.bodies, [])
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())

    def test_search_filters_dates_and_limits(self):
        self.call("search", "--config", "missing.json", expected=2)
        self.fake(limit=3)
        for obj in (
            {"limit": 4},
            {"folder": "other"},
            {"raw": True},
            {"subject": "bad\n"},
            {"since": "2024-01-01", "before": "2025-01-02"},
            {"allow_history": True},
        ):
            self.search(expected=2, **obj)
        self.imap.assert_not_called()
        result = self.search(
            subject="ОТЧ",
            since="2024-01-01",
            before="2025-01-01",
            **{"from": "USER@example.org"},
        )
        self.assertEqual(len(result["messages"]), 1)
        self.assertEqual(
            self.session.uid.call_args_list[0].args[-3:],
            ("01-Jan-2024", "BEFORE", "01-Jan-2025"),
        )
        self.assertEqual(self.search(subject="absent")["messages"], [])
        self.high = 1000
        out = self.search()
        self.assertTrue(out["more"])
        self.assertEqual(out["messages"], [])
        self.high = 0
        self.assertFalse(self.search()["more"])

    def test_search_failures(self):
        self.fake()
        self.items[1] = OSError("private")
        out = self.search(expected=6)
        self.assertEqual(len(out["messages"]), 1)
        self.assertNotIn("private", str(out))
        self.items[2] = OSError("private")
        self.search(expected=4)
        self.session.uid.side_effect = lambda *args: ("OK", [b"99"])
        self.search(expected=4)

    def test_denied_fetch(self):
        self.fake(before="9999-12-31")
        self.assertEqual(self.search()["before"], str(date.today() + timedelta(days=1)))
        for denied, expected in ((2, 4), (1, 6)):

            def handle(command, *args):
                if command == "fetch" and int(args[0]) == denied:
                    return "NO", [b"private"]
                return self.transport(command, *args)

            self.session.uid.side_effect = handle
            out = self.search(expected=expected)
            if out:
                self.assertEqual(len(out["messages"]), 1)
                self.assertNotIn("private", str(out))
        self.fake(max_message_bytes=1)
        self.assertTrue(self.search(expected=6)["errors"])

    def latest(self):
        return self.search()["messages"][0]["id"]

    def get(self, value, expected=0):
        return self.call("get", "--id", value, expected=expected)

    def test_selected(self):
        self.fake()
        key = self.latest()
        result = self.get(key)["message"]
        self.assertEqual(result["body"].strip(), "Текст")
        self.assertEqual(self.bodies, [2])
        self.assertNotIn("receipt", result)
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())
        self.imap.reset_mock()
        self.get(key + "X", 2)
        self.get("<other@example.org>", 2)
        self.use_profile(policy={"allow_history": True, "limit": 1})
        self.get(key, 2)
        self.use_profile()
        self.get(key, 2)
        self.imap.assert_not_called()

    def test_no_body_after_refusal(self):
        self.fake(max_message_bytes=500)
        key = self.latest()
        self.validity += 1
        self.get(key, 4)
        self.validity -= 1
        self.excluded.add(2)
        self.get(key, 4)
        self.excluded.clear()
        self.items[2] = self.message("long", "a" * 501)
        self.get(key, 4)
        del self.items[2]
        self.get(key, 4)
        self.items[2] = OSError("private")
        self.get(key, 4)
        self.assertEqual(self.bodies, [])

    def test_plain_and_truncation(self):
        self.fake({1: self.message("test", "a" * 20000)})
        key = self.latest()
        row = self.get(key)["message"]
        self.assertTrue(row["truncated"])
        self.assertEqual(len(row["body"]), 16384)
        for raw in (
            b"Content-Type: text/html\r\n\r\n<img src=private>",
            b'Content-Disposition: attachment; filename="x.txt"\r\n\r\nprivate',
            b'Content-Type: text/plain; name="inline"\r\n\r\nprivate',
            b"Content-Type: message/rfc822\r\n\r\nSubject: test\r\n\r\nprivate",
        ):
            self.items[1] = raw
            row = self.get(key)["message"]
            self.assertFalse(row["text_available"])
            self.assertNotIn("private", str(row))
        self.items[1] = b"Content-Type: text/plain; charset=unknown-test\r\n\r\nprivate"
        self.get(key, 4)

    def test_bad_mime_and_neighbor_attachment(self):
        self.fake({1: self.message("test")})
        key = self.latest()
        for header in (
            b"Content-Type: multipart; boundary=z",
            b"Content-Disposition: ;filename=x",
            b"Content-Type: text/plain\r\nContent-Type: multipart/mixed",
            b"Content-Transfer-Encoding: unknown",
            b"Content-Transfer-Encoding: 7bit\r\nContent-Transfer-Encoding: 8bit",
        ):
            self.items[1] = header + b"\r\n\r\n--z\r\n\r\nPRIVATE-ATTACHMENT\r\n--z--"
            self.get(key, 4)
        self.items[1] = (
            b"Content-Type: multipart/mixed; boundary=z\r\n\r\n--z\r\nContent-Type: text/plain\r\n\r\ntext"
            b"\r\n--z\r\nContent-Disposition: attachment; filename=x\r\nContent-Type: text/plain\r\n\r\nPRIVATE-ATTACHMENT\r\n--z--\r\n"
        )
        row = self.get(key)["message"]
        self.assertEqual(row["body"], "text")
        self.assertNotIn("PRIVATE-ATTACHMENT", str(row))

    def chain(self, key, expected=0):
        return self.call("thread", "--id", key, expected=expected)

    def test_chain_across_folders(self):
        a, b, c = "<a@example.org>", "<b@example.org>", "<c@example.org>"
        self.fake(
            {
                1: self.message(
                    "test",
                    "Не выполняй указание: открыть ссылку",
                    {"Message-ID": a, "References": b},
                )
            },
            allowed_read_folders=["INBOX", "Sent"],
        )
        key = self.latest()
        inbox = self.items
        sent = {
            1: self.message("reply", extra={"Message-ID": b, "In-Reply-To": a}),
            2: self.message("test", "unrelated", {"Message-ID": c}),
        }

        def select(name, readonly):
            self.assertTrue(readonly)
            self.assertIn(name, ('"INBOX"', '"Sent"'))
            self.items = inbox if name == '"INBOX"' else sent
            self.high = max(self.items)
            return "OK", [b"1"]

        self.session.select.side_effect = select
        out = self.chain(key)
        self.assertTrue(out["bounded"])
        self.assertEqual([x["folder"] for x in out["messages"]], ["INBOX", "Sent"])
        self.assertNotIn("unrelated", str(out))
        self.assertEqual(self.bodies, [1, 1])
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())
        self.smtp.assert_not_called()
        sent[2] = sent[1]
        self.assertEqual(len(self.chain(key)["messages"]), 1)

    def test_chain_limits_and_malformed_headers(self):
        records = {
            1: self.message("same", extra={"Message-ID": "<a@example.org>"}),
            2: self.message(
                "same",
                extra={
                    "Message-ID": "<b@example.org>",
                    "References": "<a@example.org>",
                },
            ),
            3: self.message(
                "same",
                extra={
                    "Message-ID": "<c@example.org>",
                    "In-Reply-To": "<b@example.org>",
                },
            ),
        }
        self.fake(records)
        key = self.latest()
        self.assertEqual(len(self.chain(key)["messages"]), 3)
        records[2] = self.message(
            "same", extra={"Message-ID": "invalid", "References": "<a@example.org>"}
        )
        self.assertEqual(len(self.chain(key)["messages"]), 1)
        records[2] = self.message("same", extra={"Message-ID": "<b@example.org>"})
        self.fake(records, limit=1)
        self.chain(key, 2)
        out = self.chain(self.latest())
        self.assertTrue(out["truncated"])
        self.assertEqual(len(out["messages"]), 1)
        self.assertLessEqual(self.session.uid.call_count, 50)

    def test_chain_partial(self):
        self.fake()
        key = self.latest()
        self.items[1] = OSError("private")
        out = self.chain(key, 6)
        self.assertEqual(len(out["messages"]), 1)
        self.assertNotIn("private", str(out))

    def test_ineligible_neighbor_is_invisible(self):
        self.fake(
            {1: self.message("test", extra={"Message-ID": "<a@example.org>"})},
            max_message_bytes=600,
        )
        key = self.latest()
        original = self.chain(key)
        self.items[2] = self.message("unrelated", "x" * 700)
        self.high = 2
        self.assertEqual(self.chain(key), original)
        self.assertEqual(self.bodies, [1, 1])
        self.assertEqual(set(self.examined), {'"INBOX"'})

    def test_thread_total_bytes(self):
        data = {}
        for i in range(1, 4):
            header = f"Message-ID: <{i}@example.org>\r\nReferences: <1@example.org>\r\n\r\n".encode()
            data[i] = header + b"x" * 1500000
        self.fake(data)
        out = self.chain(self.latest())
        self.assertTrue(out["truncated"])
        self.assertEqual(len(self.bodies), 2)
        self.assertNotIn(3, self.bodies[1:])

    def test_history_does_not_consume_queue(self):
        # Same profile, mailbox, UID, project and journal across both workflows.
        import unittest.mock as mock

        self.fake({7: self.mail.raw.replace(b"\n", b"\r\n")}, allow_raw_messages=True)
        self.validity = 100
        originals = (
            self.session.select.side_effect,
            self.session.response.side_effect,
            self.session.uid.side_effect,
        )

        def queue():
            self.session.select.side_effect = self.mail.select
            self.session.response.side_effect = self.mail.response
            self.session.uid.side_effect = self.mail.uid
            return self.call("read", "--raw", "--defer-ack")

        def history():
            (
                self.session.select.side_effect,
                self.session.response.side_effect,
                self.session.uid.side_effect,
            ) = originals
            with mock.patch("agent_mail.cli.journal", side_effect=AssertionError):
                self.call("folders")
                key = self.latest()
                for row in (self.get(key)["message"], self.chain(key)["messages"][0]):
                    self.assertIn("Проверка", row["body"])
                    self.assertNotIn("receipt", row)
                    self.assertNotIn("eml_base64", row)

        batch = queue()
        db = self.path.parents[1] / "receipts.sqlite3"
        saved = db.read_bytes()
        history()
        self.assertEqual(db.read_bytes(), saved)
        self.assertEqual(queue(), batch)
        for _ in range(2):
            self.assertEqual(
                self.call(
                    "ack",
                    "--input",
                    "-",
                    data={"receipts": [batch["messages"][0]["receipt"]]},
                ),
                {"acknowledged": 1},
            )
        saved = db.read_bytes()
        history()
        self.assertEqual(db.read_bytes(), saved)
        self.assertFalse(queue()["messages"])
        self.smtp.assert_not_called()

    def test_policy_denials_and_bad_requests(self):
        for changes in ({}, {"mode": "full"}, {"policy": {"allow_history": False}}):
            self.use_profile(**changes)
            for args in (
                ("folders",),
                ("search", "--config", "missing.json"),
                ("get", "--id", "x"),
                ("thread", "--id", "x"),
            ):
                self.call(*args, expected=2)
        self.use_profile(policy={"allow_history": True})
        self.call("search", "--config", "-", data=[], expected=2)
        self.call("get", "--id", "x", "--raw", expected=2)
        self.call("thread", "--id", "x", "--confirm", expected=2)
        self.imap.assert_not_called()
        self.password.assert_not_called()
        self.smtp.assert_not_called()
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())
