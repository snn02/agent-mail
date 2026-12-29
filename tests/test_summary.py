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
