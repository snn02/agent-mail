import unittest

import test_history


class Search(unittest.TestCase):
    setUp = test_history.HistoryCLI.setUp
    tearDown = test_history.HistoryCLI.tearDown
    use_profile = test_history.HistoryCLI.use_profile
    fake = test_history.HistoryCLI.fake
    message = staticmethod(test_history.HistoryCLI.message)
    call = test_history.HistoryCLI.call
    search = test_history.HistoryCLI.search
    rule = {"from": "user@example.org"}

    def fast(self, expected=0, **changes):
        return self.call(
            "search",
            "--config",
            "-",
            "--fast-from",
            data=self.rule | changes,
            expected=expected,
        )

    def transport(self, command, *args):
        if command == "search" and "FROM" in args:
            self.assertEqual(args[-2:], ("FROM", '"user@example.org"'))
            self.assertEqual(args[3:5], ("UNDELETED", "SINCE"))
            self.assertEqual(args[6], "BEFORE")
            lo, hi = map(int, args[2].split(":"))
            self.assertLess(hi - lo, 8192)
            return "OK", [
                " ".join(
                    str(i)
                    for i in self.items
                    if lo <= i <= hi and i not in self.excluded
                ).encode()
            ]
        return test_history.HistoryCLI.transport(self, command, *args)

    def test_sparse_dense_empty(self):
        self.fake({1: self.message("one"), 10000: self.message("two")})
        page = self.fast()
        self.assertEqual(page["selection"], "server_from")
        self.assertEqual([r["subject"] for r in page["messages"]], ["two"])
        self.assertTrue(page["more"])
        self.search(expected=2, cursor=page["cursor"], **self.rule)
        page = self.fast(cursor=page["cursor"])
        self.assertEqual([r["subject"] for r in page["messages"]], ["one"])
        self.assertFalse(page["more"])
        self.fake({i: self.message(str(i)) for i in range(1, 41)})
        page = self.fast(limit=32)
        self.assertEqual(len(page["messages"]), 32)
        self.assertEqual(len(self.fast(limit=32, cursor=page["cursor"])["messages"]), 8)
        self.items.clear()
        self.assertFalse(self.fast()["messages"])
        self.assertFalse(self.bodies)

    def test_invalid_queries(self):
        self.fake()
        self.call("search", "--config", "-", "--fast-from", data={}, expected=2)
        self.fast(expected=2, **{"from": 'bad"\r\n@example.org'})
        self.fast(expected=2, folder="Other")
        self.use_profile()
        self.fast(expected=2)
        self.password.assert_not_called()
        self.imap.assert_not_called()

    def test_no_fallback(self):
        self.fake()
        for result in (
            ("NO", [b"private"]),
            ("OK", [None]),
            ("OK", [b"1", b"2"]),
            ("OK", [b"3"]),
            ("OK", [b"1 1"]),
            ("OK", [b"1 " * 20]),
            ("OK", [b"1\n2"]),
        ):
            self.session.uid.reset_mock()
            self.session.uid.side_effect = [result]
            self.fast(expected=4)
            self.assertEqual(self.session.uid.call_count, 1)

    def test_exact_address(self):
        from test_sender import QUOTED

        addresses = [
            "user@example.org",
            QUOTED,
            "other-user@example.org",
            '"user@example.org" <other@example.org>',
            "Group: user@example.org;",
            "user@example.org\r\nFrom: other@example.org",
        ]
        self.fake(
            {
                i: self.message("Report").replace(b"user@example.org", a.encode())
                for i, a in enumerate(addresses, 1)
            }
        )
        self.items[7] = self.message("unrelated")
        query = self.rule | {"subject": "report"}
        normal = self.search(**query)["messages"]
        self.assertEqual(len(normal), 2)
        self.assertEqual(self.fast(**query)["messages"], normal)
        self.items[8] = (
            b"From: user@example.org\r\nbad\r\nFrom: other@example.org\r\n\r\n"
        )
        self.high = 8
        self.assertEqual(self.fast(expected=6, **query)["messages"], normal)
        self.assertFalse(self.bodies)

    def test_many_false_candidates(self):
        self.fake(
            {
                i: self.message("Other").replace(b"user@", b"other-user@")
                for i in range(2, 70)
            }
        )
        self.items[1] = self.message("Report")
        opts = {}
        for count in (32, 32, 5):
            self.session.uid.reset_mock()
            page = self.fast(**opts)
            self.assertEqual(
                sum(
                    call.args[0] == "fetch" for call in self.session.uid.call_args_list
                ),
                count,
            )
            if count == 32:
                self.assertEqual(page["messages"], [])
                opts = {"cursor": page["cursor"]}
        self.assertFalse(page["more"])
        self.assertEqual(len(page["messages"]), 1)
        self.assertFalse(self.bodies)

    def test_stale_index_and_server_omission(self):
        self.fake()
        normal = self.search(**self.rule)["messages"]

        def omit(command, *args):
            if "FROM" in args:
                return "OK", [b"1"]
            return self.transport(command, *args)

        self.session.uid.side_effect = omit
        self.assertEqual(self.fast()["messages"], normal[1:])
        self.excluded.add(1)
        self.session.uid.reset_mock()
        self.fast(expected=4)
        self.assertFalse(
            any(c.args[0] == "fetch" for c in self.session.uid.call_args_list)
        )
        self.session.response.side_effect = [
            ("UIDVALIDITY", [b"123"]),
            ("UIDNEXT", [b"3"]),
            ("UIDVALIDITY", [b"124"]),
        ]
        self.fast(expected=4)
        self.assertFalse(self.bodies)

    span = {"since": "2024-01-01", "before": "2026-01-01"}

    def long(self, expected=0, **changes):
        return self.call(
            "search",
            "--long-period",
            "--config",
            "-",
            data=self.span | changes,
            expected=expected,
        )

    def test_long_bounds(self):
        self.fake(since="2024-01-01", before="2026-01-01")
        for data in ({}, {"since": "2024-01-01"}, {"before": "2026-01-01"}):
            self.call("search", "--long-period", "--config", "-", data=data, expected=2)
        self.long(expected=2, since="2023-12-31")
        self.long(expected=2, before="2026-01-02")
        self.fake()
        self.long(expected=2, since="2000-01-01")
        self.search(before="0001-01-01", expected=2)
        self.search(expected=2, **self.span)
        self.imap.assert_not_called()

    def dated(self):
        from datetime import date
        from agent_mail.inbox import MONTHS

        def day(value):
            d, m, y = value.split("-")
            return date(int(y), MONTHS.index(m) + 1, int(d))

        def transport(command, *args):
            if command == "search":
                self.excluded = {
                    i
                    for i, d in self.dates.items()
                    if not day(args[5]) <= date.fromisoformat(d) < day(args[7])
                }
            return self.transport(command, *args)

        self.session.uid.side_effect = transport

    def test_year_boundaries_and_new_mail(self):
        self.dates = {
            1: "2025-12-31",
            2: "2024-12-31",
            3: "2024-12-30",
            4: "2024-02-29",
            5: "2026-01-01",
            6: "2024-01-01",
        }
        self.fake({i: self.message(str(i)) for i in self.dates})
        self.dated()
        baseline = []
        for a, b in (("2024-12-31", "2026-01-01"), ("2024-01-01", "2024-12-31")):
            baseline += self.search(since=a, before=b)["messages"]
        page = self.long(limit=1)
        rows = page["messages"]
        self.items[7] = self.message("late")
        self.high = 7
        self.dates[7] = "2024-06-01"
        while page["more"]:
            page = self.long(cursor=page["cursor"], limit=1)
            rows.extend(page["messages"])
        self.assertEqual(rows, baseline)
        self.assertEqual([r["subject"] for r in rows], ["2", "1", "6", "4", "3"])
        self.assertFalse(self.bodies)
        for row in rows:
            self.assertEqual(
                self.call("get", "--id", row["id"])["message"]["subject"],
                row["subject"],
            )

    def test_empty_interval_and_permissions(self):
        self.fake({1: self.message("early")})
        self.dates = {1: "2024-02-29"}
        self.dated()
        data = self.span | self.rule

        def page(expected=0):
            return self.call(
                "search",
                "--fast-from",
                "--long-period",
                "--config",
                "-",
                data=data,
                expected=expected,
            )

        result = page()
        self.assertTrue(result["more"])
        self.assertFalse(result["messages"])
        data["cursor"] = result["cursor"]
        self.assertEqual(len(page()["messages"]), 1)
        self.imap.reset_mock()
        self.long(expected=2, **data)
        self.use_profile(policy={"allow_history": True, "limit": 25})
        page(2)
        self.imap.assert_not_called()

    def large(self, expected=0, **data):
        return self.call(
            "search", "--large-headers", "--config", "-", data=data, expected=expected
        )

    def test_large_permissions(self):
        for value in (False, 1, "yes", None):
            self.fake(allow_large_headers=value)
            self.large(2)
        self.fake(allow_raw_messages=True, allow_attachments=True)
        self.large(2)
        self.search(expected=2, allow_large_headers=True)
        self.use_profile(policy={"allow_large_headers": True})
        self.large(2)
        self.imap.assert_not_called()
        self.password.assert_not_called()

    def test_large_header_limits_and_reauthorization(self):
        limit = 2 << 20
        raw = self.message("Report").ljust(limit + 1, b" ")
        self.fake(
            {1: raw, 2: raw[:-1], 3: raw[:-2]},
            allow_large_headers=True,
            allow_attachments=True,
        )
        self.assertEqual(len(self.search(expected=6)["messages"]), 2)
        small, exact, big = self.large()["messages"]
        self.assertTrue(big["headers_only"])
        for row in (exact, small):
            self.assertNotIn("headers_only", row)
        self.search(expected=2, cursor=self.large(limit=1)["cursor"], limit=1)
        for command in ("get", "thread"):
            self.call(command, "--id", big["id"], expected=4)
        self.call("attachment", "--id", big["id"], "--list", expected=4)
        self.assertFalse(self.bodies)
        self.use_profile(
            mode="drafts",
            smtp=None,
            policy={
                "allow_history": True,
                "allow_large_headers": True,
                "draft_folder": "Drafts",
            },
        )
        big_id = self.large()["messages"][-1]["id"]
        self.call(
            "draft",
            "preview",
            "--input",
            "-",
            data={
                "id": big_id,
                "key": "a" * 32,
                "to": "agent@example.org",
                "subject": "Re: Report",
                "body": "test",
            },
            expected=4,
        )
        self.assertFalse(self.bodies)
        self.session.append.assert_not_called()
        self.fake({1: raw}, allow_large_headers=True, max_message_bytes=limit)
        self.assertFalse(self.large(6)["messages"])
        self.assertFalse(self.bodies)
        self.fake(
            {1: b"Subject: " + b"a" * 16384 + b"\r\n\r\n"}, allow_large_headers=True
        )
        self.assertFalse(self.large(6)["messages"])
        self.assertFalse(self.bodies)

    def test_large_absolute_cap(self):
        self.fake({1: self.message("test")}, allow_large_headers=True)
        for size, status in ((50 << 20, 0), ((50 << 20) + 1, 6)):
            raw = b"From: user@example.org\r\n\r\n"
            self.session.uid.side_effect = [
                ("OK", [b"1"]),
                ("OK", [(f"1 (UID 1 FLAGS () RFC822.SIZE {size}".encode(), raw), b")"]),
            ]
            self.assertEqual(len(self.large(status)["messages"]), int(status == 0))
        self.assertTrue(
            all(
                "HEADER.FIELDS" in c.args[2]
                for c in self.session.uid.call_args_list
                if c.args[0] == "fetch"
            )
        )

    def test_skip_reasons(self):
        target = self.message("Report")
        self.fake(
            {
                1: target,
                2: target + b"x" * (2 << 20),
                3: b"Subject: " + b"private" * 3000 + b"\r\n\r\n",
                4: b"From: hidden-test-value@example.org\r\nmalformed\r\n\r\n",
                5: target.replace(b"user@", b"private@"),
            }
        )
        plain = self.search(expected=6, **self.rule)
        out = self.call(
            "search", "--config", "-", "--diagnostics", expected=6, data=self.rule
        )
        self.assertEqual(
            out.pop("diagnostics"),
            dict(
                missing_from=0,
                invalid_from=0,
                different_from=1,
                message_too_large=1,
                headers_too_large=1,
                header_parse_error=1,
            ),
        )
        self.assertEqual(out, plain)
        self.assertEqual(len(out["errors"]), 3)
        self.assertNotIn("private", str(out))
        self.assertFalse(self.bodies)
        self.items[1] = OSError("hidden-test-value")
        self.items[5] = target
        page = self.call(
            "search",
            "--config",
            "-",
            "--diagnostics",
            "--fast-from",
            expected=6,
            data=self.rule,
        )
        self.assertEqual(sum(page["diagnostics"].values()), 3)
        self.assertNotIn("private", str(page))
        self.assertFalse(self.bodies)

    def test_empty_not_oversized(self):
        self.fake({1: b""})
        out = self.call(
            "search", "--config", "-", "--diagnostics", expected=6, data=self.rule
        )
        self.assertEqual(out["diagnostics"]["invalid_size"], 1)
        self.assertNotIn("message_too_large", out["diagnostics"])
        self.assertFalse(out["messages"] or self.bodies)

    def resumable(self, expected=0, **changes):
        return self.call(
            "search",
            "--config",
            "-",
            "--resumable",
            "--long-period",
            "--fast-from",
            data=self.span | self.rule | changes,
            expected=expected,
        )

    def test_disconnect_resume_and_new_arrivals(self):
        self.dates = {
            1: "2025-01-03",
            2: "2025-01-04",
            3: "2025-01-05",
            4: "2024-01-01",
        }
        self.fake({i: self.message(str(i)) for i in self.dates})
        self.dated()
        baseline = self.resumable()
        expected = (
            baseline["messages"] + self.resumable(cursor=baseline["cursor"])["messages"]
        )
        self.items[2] = OSError("private")
        partial = self.resumable(expected=6)
        self.assertTrue(partial["more"])
        self.assertNotIn("private", str(partial))
        self.assertNotIn("user", partial["cursor"])
        self.items[2] = self.message("2")
        self.items[5] = self.message("5")
        self.dates[5] = "2024-01-02"
        self.high = 5
        self.session.uid.reset_mock()
        rest = self.resumable(cursor=partial["cursor"])
        tail = self.resumable(cursor=rest["cursor"])
        self.assertEqual(
            expected, partial["messages"] + rest["messages"] + tail["messages"]
        )
        self.assertNotIn(
            "3",
            [
                c.args[1]
                for c in self.session.uid.call_args_list
                if c.args[0] == "fetch"
            ],
        )
        self.assertFalse(tail["more"])
        self.assertFalse(self.bodies)

    def test_before_results_and_between_intervals(self):
        import json
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from agent_mail.cli import main

        self.fake()
        self.dates = {1: "2024-02-29", 2: "2025-01-01"}
        self.dated()
        dated = self.session.uid.side_effect
        data = self.span | self.rule
        for expected in ("2", "1"):
            self.session.uid.side_effect = OSError("private")
            err, out = io.StringIO(), io.StringIO()
            stream = io.TextIOWrapper(io.BytesIO(json.dumps(data).encode()))
            with patch("sys.stdin", stream), redirect_stderr(err), redirect_stdout(out):
                self.assertEqual(
                    4,
                    main(
                        [
                            "search",
                            "--config",
                            "-",
                            "--account",
                            "test",
                            "--resumable",
                            "--long-period",
                            "--fast-from",
                        ]
                    ),
                )
            self.assertEqual(out.getvalue(), "")
            self.assertNotIn("private", err.getvalue())
            self.session.uid.side_effect = dated
            page = self.resumable(cursor=json.loads(err.getvalue())["cursor"])
            self.assertEqual(
                [r["id"].split(".")[3] for r in page["messages"]], [expected]
            )
            data["cursor"] = page["cursor"]
        self.assertFalse(page["more"])

    def test_renewal_refused(self):
        from unittest.mock import patch
        import time

        self.fake()
        cursor = self.resumable(limit=1)["cursor"]
        self.imap.reset_mock()
        with patch("agent_mail.history.time.time", return_value=time.time() + 86401):
            self.resumable(2, limit=1, cursor=cursor)
        self.resumable(2, limit=1, cursor=cursor, subject="x")
        self.long(2, limit=1, cursor=cursor, **self.rule)
        self.call("search", "--config", "-", "--resumable", data={}, expected=2)
        self.imap.assert_not_called()
        self.validity += 1
        self.resumable(4, limit=1, cursor=cursor)

    def test_removed_after_page(self):
        self.fake()
        page = self.resumable(limit=1)
        self.items.clear()
        rest = self.resumable(limit=1, cursor=page["cursor"])
        self.assertFalse(rest["messages"])
        self.assertFalse(self.bodies)

    def test_disconnect_after_skipped_message(self):
        self.fake({2: b"From: a@example.org\r\nbad\r\n\r\n", 1: OSError("private")})
        out = self.resumable(expected=6)
        self.assertFalse(out["messages"])
        self.assertEqual(len(out["errors"]), 2)
        self.assertTrue(out["cursor"])
        self.items[1] = self.message("one")
        rest = self.resumable(cursor=out["cursor"])
        self.assertEqual([r["subject"] for r in rest["messages"]], ["one"])
        self.assertFalse(self.bodies)

    def test_resume_before_snapshot_and_c1(self):
        self.fake()
        legacy = self.search(limit=1)["cursor"]
        self.assertTrue(legacy.startswith("c1."))
        self.resumable(2, cursor=legacy, limit=1)
        self.assertFalse(self.search(cursor=legacy, limit=1)["more"])
        self.session.select.side_effect = OSError("private")
        self.resumable(4)

    def test_disconnect_on_logout(self):
        import imaplib

        for latest in (None, b"Malformed\r\n\r\n", self.message("late")):
            with self.subTest(empty=latest is None):
                self.fake({1: self.message("early")})
                self.dates = {1: "2024-01-01"}
                if latest is not None:
                    self.dates[2] = "2025-01-01"
                    self.high = 2
                    self.items[2] = latest
                self.dated()
                exit_session = self.imap.return_value.__exit__
                exit_session.side_effect = imaplib.IMAP4.abort("hidden-test-value")

                def page(**changes):
                    return self.call(
                        "search",
                        "--config",
                        "-",
                        "--long-period",
                        "--resumable",
                        "--diagnostics",
                        expected=6,
                        data=self.rule | self.span | changes,
                    )

                first = page()
                self.assertTrue(first["more"] and first["cursor"])
                self.assertEqual(
                    len(first["messages"]),
                    int(2 in self.items and latest != b"Malformed\r\n\r\n"),
                )
                if latest == b"Malformed\r\n\r\n":
                    self.assertEqual(first["diagnostics"]["header_parse_error"], 1)
                    self.assertEqual(len(first["errors"]), 2)
                self.session.uid.reset_mock()
                last = page(cursor=first["cursor"])
                self.assertEqual([r["subject"] for r in last["messages"]], ["early"])
                self.assertFalse(last["more"] or last["cursor"])
                self.assertEqual(
                    [
                        c.args[1]
                        for c in self.session.uid.call_args_list
                        if c.args[0] == "fetch"
                    ],
                    ["1"],
                )
                exit_session.side_effect = None
