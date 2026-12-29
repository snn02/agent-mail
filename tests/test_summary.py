import unittest

import test_recipient


class Summary(unittest.TestCase):
    def setUp(self):
        test_recipient.Recipient.setUp(self)
        self.imap.return_value = self.session
        self.session.__enter__.return_value = self.session
        self.session.logout.return_value = ("BYE", [b"closed"])

    def tearDown(self):
        for method, args, kwargs in self.session.method_calls:
            self.assertIn(
                method, {"login", "select", "response", "uid", "logout", "shutdown"}
            )
            if method == "select":
                self.assertIs(kwargs.get("readonly"), True)
            if method == "uid":
                self.assertIn(args[0], ("search", "fetch"))
                if args[0] == "fetch":
                    self.assertIn("BODY.PEEK[HEADER.FIELDS", args[2])
        self.smtp.assert_not_called()

    use_profile = test_recipient.Recipient.use_profile
    fake = test_recipient.Recipient.fake
    message = staticmethod(test_recipient.Recipient.message)
    call = test_recipient.Recipient.call
    search = test_recipient.Recipient.search
    transport = test_recipient.Recipient.transport
    sample = test_recipient.Recipient.sample
    target = test_recipient.Recipient.target

    def summary(self, *args, expected=0, **data):
        return self.call(
            "search", "--summary", "--config", "-", *args, data=data, expected=expected
        )

    def test_exact_schema_and_subject(self):
        self.fake()
        result = self.summary(subject="отчёт")
        self.assertEqual(
            result,
            dict(
                pages=1,
                matched=1,
                different=1,
                skipped=0,
                reasons={},
                stop="end",
                server_filter=False,
            ),
        )
        self.assertEqual(
            result["matched"], len(self.search(subject="отчёт")["messages"])
        )
        self.fake({})
        self.assertEqual(self.summary(), dict(result, matched=0, different=0))
        self.assertFalse(self.bodies)

    def test_both_fields_count_once(self):
        self.fake(
            {
                1: self.sample("To: person@example.org\r\nCc: person@example.org"),
                2: self.sample("Cc: person@example.org"),
                3: self.sample("To: x@example.org"),
                4: self.sample("Cc: x@example.org"),
            }
        )
        data = dict(to=self.target, include_cc=True)
        for option in ([], ["--fast-to"]):
            result = self.summary(*option, **data)
            self.assertEqual(
                result,
                dict(
                    pages=1,
                    matched=2,
                    different=2,
                    skipped=0,
                    reasons={},
                    stop="end",
                    server_filter=bool(option),
                ),
            )
            self.assertEqual(len(self.search(**data)["messages"]), 2)
        direct = self.summary(to=self.target, expected=6)
        self.assertEqual(
            (direct["matched"], direct["reasons"]), (1, {"missing_recipient": 2})
        )

    def test_first_reason_only(self):
        self.fake(
            {
                1: self.sample("To: broken"),
                2: self.sample("To: broken", "other"),
                3: self.message("Report", "x" * (2 << 20)),
                4: self.sample("To: person@example.org"),
            }
        )
        result = self.summary(to=self.target, subject="report", expected=6)
        self.assertEqual(
            result,
            dict(
                pages=1,
                matched=1,
                different=1,
                skipped=2,
                reasons={"message_too_large": 1, "invalid_recipient": 1},
                stop="end",
                server_filter=False,
            ),
        )
        self.assertFalse(self.bodies)

    def test_sender_and_limit(self):
        self.fake(
            {
                1: self.message("Report"),
                2: self.message("other").replace(b"user@", b"other@"),
            }
        )
        data = {"from": "user@example.org"}
        self.assertEqual(
            self.summary(**data)["matched"], len(self.search(**data)["messages"])
        )
        self.assertEqual(self.summary(**data)["different"], 1)
        self.fake()
        self.assertEqual(self.summary(limit=1, expected=6)["stop"], "budget")

    def test_reject_before_network(self):
        self.fake()
        for option in (
            "--diagnostics",
            "--resumable",
            "--large-headers",
            "--fast-to",
            "--fast-from",
        ):
            self.summary(option, expected=2)
        for rule in (
            dict(cursor="private"),
            dict(folder="Other"),
            dict(include_cc=True),
            dict(limit=33),
        ):
            self.summary(**rule, expected=2)
        self.use_profile()
        self.summary(expected=2)
        self.password.assert_not_called()
        self.imap.assert_not_called()

    def test_failed_page(self):
        self.fake({1: OSError("hidden-test-value"), 2: self.message("Report")})
        self.assertEqual(
            self.summary(expected=6),
            dict(
                pages=0,
                matched=1,
                different=0,
                skipped=0,
                reasons={},
                stop="failure",
                server_filter=False,
            ),
        )
        self.fake({1: OSError("hidden-test-value")})
        self.summary(expected=4)
        self.assertEqual(self.imap.call_count, 2)

    def test_wire_logout_failure(self):
        import io
        from test_protocol import Wire

        class BrokenLogout(Wire):
            def send(self, data):
                if data.endswith(b" LOGOUT\r\n"):
                    self.calls.append(b"LOGOUT")
                    if self.mode == "timeout":
                        raise TimeoutError("hidden-test-value")
                    self.stream = io.BytesIO(
                        data.split()[0] + b" NO hidden-test-value\r\n"
                    )
                    return
                super().send(data)

            def shutdown(self):
                self.closed = True
                super().shutdown()

        self.fake()
        for mode in ("timeout", "refused", "ok"):
            wire = Wire() if mode == "ok" else BrokenLogout(mode)
            self.imap.return_value = wire
            result = self.summary(expected=0 if mode == "ok" else 6)
            self.assertEqual(result["pages"], 1)
            self.assertEqual(result["stop"], "end" if mode == "ok" else "failure")
            self.assertEqual(wire.calls.count(b"LOGOUT"), 1)
            if mode != "ok":
                self.assertTrue(wire.closed)

    def test_bad_budget_without_network(self):
        self.fake()
        for value in ("0", "9", "-1", "1.5", "01", "1_0", "１２", "1e1"):
            self.summary("--pages", value, expected=2)
        self.summary("--pages", "1", "--pages", "2", expected=2)
        self.call("search", "--config", "-", "--pages", "2", data={}, expected=2)
        self.password.assert_not_called()
        self.imap.assert_not_called()

    def test_empty_page_then_match(self):
        self.fake({1: self.message("Report")})
        self.high = 65
        self.assertEqual(
            self.summary("--pages", "2", expected=6),
            dict(
                pages=2,
                matched=0,
                different=0,
                skipped=0,
                reasons={},
                stop="budget",
                server_filter=False,
            ),
        )
        self.assertEqual(self.imap.call_count, 2)
        self.assertEqual(
            self.summary("--pages", "8"),
            dict(
                pages=3,
                matched=1,
                different=0,
                skipped=0,
                reasons={},
                stop="end",
                server_filter=False,
            ),
        )
        self.assertEqual(self.imap.call_count, 5)

    def test_limit_is_per_page(self):
        self.fake({i: self.message("report") for i in range(1, 10)})
        first = self.summary("--pages", "8", limit=1, expected=6)
        self.assertEqual(
            (first["matched"], first["pages"], first["stop"]), (8, 8, "budget")
        )
        self.assertEqual(self.imap.call_count, 8)
        second = self.summary("--pages", "3", limit=3)
        self.assertEqual(
            (second["matched"], second["pages"], second["stop"]), (9, 3, "end")
        )
        self.assertEqual(self.imap.call_count, 11)

    def test_first_skip_then_success(self):
        self.fake(
            {33: self.sample("To: broken"), 1: self.sample("To: person@example.org")}
        )
        result = self.summary("--pages", "2", expected=6, to=self.target)
        self.assertEqual(
            result,
            dict(
                pages=2,
                matched=1,
                different=0,
                skipped=1,
                reasons={"invalid_recipient": 1},
                stop="end",
                server_filter=False,
            ),
        )

    def test_stop_after_uidvalidity_change(self):
        self.fake()
        original = self.session.response.side_effect

        def switch(key):
            if key == "UIDVALIDITY":
                self.validity += 1
            return original(key)

        self.session.response.side_effect = switch
        result = self.summary("--pages", "8", limit=1, expected=6)
        self.assertEqual(
            (result["matched"], result["pages"], result["stop"]), (1, 1, "failure")
        )
        self.assertEqual(self.imap.call_count, 2)

    def test_connection_lost_or_logout(self):
        self.fake(
            {
                1: OSError("hidden-test-value"),
                2: self.message("report"),
                3: self.message("report"),
            }
        )
        result = self.summary("--pages", "8", limit=1, expected=6)
        self.assertEqual(
            (result["matched"], result["pages"], result["stop"]), (2, 2, "failure")
        )
        self.assertEqual(self.imap.call_count, 3)
        self.fake()
        self.session.logout.side_effect = OSError("hidden-test-value")
        result = self.summary("--pages", "8", limit=1, expected=6)
        self.assertEqual(
            (result["matched"], result["pages"], result["stop"]), (1, 1, "failure")
        )
        self.assertEqual(self.imap.call_count, 4)

    def test_long_interval_and_fast_recipient(self):
        self.fake({1: self.sample("To: person@example.org")})

        def dated(command, *args):
            if command == "search" and args[5] != "01-Jan-2024":
                return "OK", [b""]
            return self.transport(command, *args)

        self.session.uid.side_effect = dated
        result = self.summary(
            "--pages",
            "2",
            "--long-period",
            "--fast-to",
            since="2024-01-01",
            before="2025-02-01",
            to=self.target,
        )
        self.assertEqual(
            result,
            dict(
                pages=2,
                matched=1,
                different=0,
                skipped=0,
                reasons={},
                stop="end",
                server_filter=True,
            ),
        )

    def test_wire_bad_capability_after_valid_page(self):
        import io
        from test_protocol import Wire

        class Page(Wire):
            def send(self, data):
                tag, cmd = data.rstrip().split(b" ", 1)
                if self.mode == "broken" and cmd == b"CAPABILITY":
                    self.stream = io.BytesIO(
                        b"* CAPABILITY IMAP4rev1 \xff\r\n" + tag + b" OK done\r\n"
                    )
                elif cmd.startswith(b"UID SEARCH "):
                    self.stream = io.BytesIO(
                        b"* SEARCH 1 7\r\n" + tag + b" OK done\r\n"
                    )
                else:
                    super().send(data)

        self.fake()

        def connect(*args, **kwargs):
            return Page("normal" if self.imap.call_count == 1 else "broken")

        self.imap.side_effect = connect
        result = self.summary("--pages", "8", limit=1, expected=6)
        self.assertEqual(
            (result["matched"], result["pages"], result["stop"]), (1, 1, "failure")
        )
        self.assertEqual(self.imap.call_count, 2)
        self.summary(expected=1)
