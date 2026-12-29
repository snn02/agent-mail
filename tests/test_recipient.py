import unittest

import test_history


class Recipient(unittest.TestCase):
    setUp = test_history.HistoryCLI.setUp
    tearDown = test_history.HistoryCLI.tearDown
    use_profile = test_history.HistoryCLI.use_profile
    fake = test_history.HistoryCLI.fake
    message = staticmethod(test_history.HistoryCLI.message)
    call = test_history.HistoryCLI.call
    search = test_history.HistoryCLI.search

    def transport(self, command, *args):
        if command == "search" and "TO" in args:
            value = f'"{self.target}"'
            self.assertEqual(args[:2], (None, "UID"))
            self.assertEqual(args[3:5], ("UNDELETED", "SINCE"))
            self.assertEqual(args[6], "BEFORE")
            self.assertIn(args[8:], (("OR", "TO", value, "CC", value), ("TO", value)))
            low, high = map(int, args[2].split(":"))
            self.assertLess(high - low, 8192)
            return "OK", [
                " ".join(
                    str(i)
                    for i in self.items
                    if low <= i <= high and i not in self.excluded
                ).encode()
            ]
        return test_history.HistoryCLI.transport(self, command, *args)

    target = "person@example.org"

    def sample(self, fields, subject="Report"):
        return fields.encode() + b"\r\n" + self.message(subject, self.target)

    def test_exact_and_legacy(self):
        self.fake(
            {
                1: self.sample("To: person@example.org.test"),
                2: self.sample(
                    'To: "Other, Hidden" <hidden-test-value@example.org>,\r\n =?UTF-8?B?0JjQsg==?= <PERSON@example.org>'
                ),
                3: self.sample("Cc: person@example.org\r\nBcc: person@example.org"),
                4: self.sample("To: xperson@example.org"),
                5: self.sample("To: person@example.org", "other"),
            }
        )
        rows = self.search(
            to=self.target, subject="REPort", **{"from": "user@example.org"}
        )["messages"]
        self.assertEqual(
            [(r["matched_recipient"], r["seen"]) for r in rows], [("to", True)]
        )
        self.assertNotIn(self.target, str(rows))
        self.assertIn("IN-REPLY-TO TO)]<0.16385>", self.session.uid.call_args.args[2])
        self.assertFalse(
            self.search(to=self.target, **{"from": "other@example.org"})["messages"]
        )
        old = self.search()["messages"]
        self.assertEqual(len(old), 5)
        self.assertNotIn("matched_recipient", old[0])
        self.assertIn("IN-REPLY-TO)]<0.16385>", self.session.uid.call_args.args[2])
        self.assertFalse(self.bodies)

    def test_refuse_before_credentials(self):
        self.fake()
        for value in (
            None,
            1,
            [],
            {},
            True,
            "",
            "a@b, a@example.org",
            "N <a@example.org>",
            self.target + "\r\n",
        ):
            self.search(expected=2, to=value)
        self.search(expected=2, folder="Sent", to=self.target)
        self.fake(allow_history=False)
        self.search(expected=2, to=self.target)
        self.password.assert_not_called()
        self.imap.assert_not_called()

    def test_reject_entire_ambiguous_list(self):
        addr = self.target
        cases = [
            addr + ",",
            addr + ", bad",
            "List: " + addr + ";",
            addr + "\r\nTo: " + addr,
            '"' + addr + '" <other@example.org>',
            addr + ', "broken',
            (addr + ",") * 100 + addr,
            "hidden-test-value <" + addr + "> (comment)",
        ]
        self.fake({i: self.sample("To: " + case) for i, case in enumerate(cases, 1)})
        page = self.search(expected=6, to=addr)
        self.assertFalse(page["messages"])
        self.assertEqual(len(page["errors"]), len(cases))

    def test_combined_header_cap(self):
        prefix = "To: " + self.target + "\r\nX-Pad: "
        n = 16384 - len(self.sample(prefix).partition(b"\r\n\r\n")[0]) - 4
        self.fake(
            {1: self.sample(prefix + "x" * n), 2: self.sample(prefix + "x" * (n + 1))}
        )
        out = self.search(expected=6, to=self.target)
        self.assertEqual(len(out["messages"]), 1)
        self.assertEqual(len(out["errors"]), 1)

    def test_explicit_copies(self):
        addr = self.target
        self.fake(
            {
                1: self.sample("Cc: " + addr),
                2: self.sample("To: " + addr + "\r\nCc: " + addr),
                3: self.sample("To: " + addr + "\r\nCc: hidden-test-value@example.org"),
                4: self.sample("Bcc: " + addr),
            }
        )
        self.assertEqual(len(self.search(to=addr, include_cc=False)["messages"]), 2)
        self.assertIn("IN-REPLY-TO TO)]", self.session.uid.call_args.args[2])
        rows = self.search(to=addr, include_cc=True)["messages"]
        self.assertEqual([r["matched_recipient"] for r in rows], ["to", "both", "cc"])
        self.assertIn(
            "IN-REPLY-TO TO CC)]<0.16385>", self.session.uid.call_args.args[2]
        )
        self.assertNotIn(addr, str(rows))
        self.assertFalse(self.bodies)

    def test_ambiguous_copy(self):
        self.fake(
            {
                1: self.sample(
                    "To: " + self.target + "\r\nCc: bad\r\nCc: " + self.target
                ),
                2: self.sample("To: list: a@example.org;\r\nCc: " + self.target),
            }
        )
        result = self.search(expected=6, to=self.target, include_cc=True)
        self.assertEqual(len(result["errors"]), 2)
        self.assertFalse(result["messages"])

    def test_copy_validation(self):
        self.fake()
        for value in (True, False):
            self.search(expected=2, include_cc=value)
        for value in (1, "yes", [], None):
            self.search(expected=2, to=self.target, include_cc=value)
        self.search(expected=2, to=self.target, include_cc=True, folder="Sent")
        self.password.assert_not_called()
        self.imap.assert_not_called()

    def fast(self, *flags, expected=0, **changes):
        return self.call(
            "search",
            "--config",
            "-",
            "--fast-to",
            *flags,
            data={"to": self.target} | changes,
            expected=expected,
        )

    def test_prefilter(self):
        item = self.sample("To: " + self.target)
        self.fake(
            {
                1: item,
                10000: self.sample("To: x" + self.target),
                9999: self.sample("Cc: " + self.target),
            }
        )
        empty = self.fast()
        self.assertEqual(empty["selection"], "server_to")
        self.assertFalse(empty["messages"])
        self.assertTrue(empty["more"])
        self.assertEqual(len(self.fast(cursor=empty["cursor"])["messages"]), 1)
        self.session.uid.reset_mock()
        out = self.fast(
            "--long-period",
            since="2024-01-01",
            before="2026-01-01",
            include_cc=True,
            subject="Rep",
            **{"from": "user@example.org"},
        )
        self.assertEqual(out["selection"], "server_to_cc")
        self.assertIn("OR", self.session.uid.call_args_list[0].args)
        self.assertNotIn("FROM", self.session.uid.call_args_list[0].args)
        self.assertEqual([x["matched_recipient"] for x in out["messages"]], ["cc"])
        self.assertFalse(self.bodies)

    def test_dense_and_omissions(self):
        self.fake({i: self.sample("To: " + self.target, str(i)) for i in range(1, 41)})

        def collect(query):
            page = query(limit=32)
            return page["messages"] + query(limit=32, cursor=page["cursor"])["messages"]

        self.assertEqual(
            collect(self.fast), collect(lambda **kw: self.search(to=self.target, **kw))
        )
        self.excluded = set(self.items)
        self.session.uid.reset_mock()
        self.assertFalse(self.fast()["messages"])
        self.assertEqual(self.session.uid.call_count, 1)
        self.assertFalse(self.bodies)

    def test_refusal_and_boundaries(self):
        self.fake({1: self.sample("To: " + self.target)})
        self.fast("--fast-from", expected=2, **{"from": "user@example.org"})
        self.fast(folder="Other", expected=2)
        self.call("search", "--config", "-", "--fast-to", data={}, expected=2)
        self.password.assert_not_called()
        for result in (
            ("NO", [b"hidden-test-value"]),
            ("OK", [b"1 1"]),
            ("OK", [b"2"]),
            ("OK", [b"1" * 12]),
            ("OK", [None]),
        ):
            self.session.uid.reset_mock()
            self.session.uid.side_effect = [result]
            self.fast(expected=4)
            self.assertEqual(self.session.uid.call_count, 1)
        self.session.uid.side_effect = [("OK", [b"1"]), ("OK", [b""])]
        self.fast(expected=4)
        self.assertFalse(self.bodies)

    span = {"since": "2024-01-01", "before": "2026-01-01"}

    def resume(self, expected=0, **changes):
        return self.fast(
            "--resumable", "--long-period", expected=expected, **(self.span | changes)
        )

    def test_diagnostics(self):
        self.fake(
            {
                1: self.sample("To: hidden-test-value@example.org"),
                2: self.sample("Cc: " + self.target),
                3: self.sample("To: hidden-test-value"),
                4: self.sample("To: " + self.target),
                5: self.sample("To: hidden-test-value", "different"),
                6: self.sample("To: other@example.org").replace(b"user@", b"someone@"),
            }
        )
        out = self.fast(
            "--diagnostics",
            expected=6,
            subject="Report",
            **{"from": "user@example.org"},
        )
        self.assertEqual(
            out["diagnostics"],
            dict(
                missing_recipient=1,
                different_recipient=1,
                invalid_recipient=1,
                missing_from=0,
                different_from=1,
                invalid_from=0,
            ),
        )
        page = self.fast("--diagnostics", expected=6, include_cc=True, subject="Report")
        self.assertEqual(
            page["diagnostics"],
            dict(missing_recipient=0, different_recipient=2, invalid_recipient=1),
        )
        self.assertEqual(len(page["messages"]), 2)
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())

    def test_filter_binding(self):
        self.fake(
            {i: self.sample("To: " + self.target) for i in [1, 2]},
            allow_large_headers=True,
        )
        for query in (self.search, self.resume):
            cursor = query(to=self.target, limit=1)["cursor"]
            self.assertNotIn(self.target, cursor)
            self.password.reset_mock()
            query(expected=2, cursor=cursor, to="other@example.org", limit=1)
            query(expected=2, cursor=cursor, to=self.target, include_cc=True, limit=1)
            self.fast(expected=2, cursor=cursor, limit=1)
            self.password.assert_not_called()
        self.fast(
            "--resumable",
            "--long-period",
            "--large-headers",
            expected=2,
            cursor=cursor,
            limit=1,
            **self.span,
        )
        self.fake()
        self.resume(2, limit=1, cursor=cursor)
        self.password.assert_not_called()

    def test_header_only(self):
        raw = self.sample("To: " + self.target).ljust((2 << 20) + 1, b" ")
        self.fake({1: raw}, allow_large_headers=True)
        self.assertEqual(
            self.fast("--diagnostics", expected=6)["diagnostics"]["message_too_large"],
            1,
        )
        row = self.fast("--large-headers")["messages"][0]
        self.assertTrue(row["headers_only"])
        self.call("get", "--id", row["id"], expected=4)
        self.assertFalse(self.bodies)

    def test_midpage_and_logout(self):
        item = self.sample("To: " + self.target)
        self.fake({1: item, 2: OSError("hidden-test-value"), 3: item})
        partial = self.resume(6)
        self.items[2] = item
        self.session.uid.reset_mock()
        self.imap.return_value.__exit__.side_effect = OSError("hidden-test-value")
        page = self.resume(6, cursor=partial["cursor"])
        self.assertEqual(
            [r["id"].split(".")[3] for r in partial["messages"] + page["messages"]],
            ["3", "2", "1"],
        )
        self.assertFalse(
            any(c.args[:2] == ("fetch", "3") for c in self.session.uid.call_args_list)
        )
        self.items.clear()
        tail = self.resume(6, cursor=page["cursor"])
        self.assertFalse(tail["more"] or tail["cursor"] or tail["messages"])

    def test_empty_interval_then_failure(self):
        import json
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from agent_mail.cli import main

        self.fake({1: self.sample("To: " + self.target)})
        self.excluded = {1}
        first = self.resume()
        self.assertTrue(first["more"])
        self.assertFalse(first["messages"])
        data = self.span | {"cursor": first["cursor"], "to": self.target}
        self.session.uid.side_effect = OSError("hidden-test-value")
        err, out = io.StringIO(), io.StringIO()
        with (
            patch("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode()))),
            redirect_stderr(err),
            redirect_stdout(out),
        ):
            self.assertEqual(
                main(
                    [
                        "search",
                        "--account",
                        "test",
                        "--config",
                        "-",
                        "--fast-to",
                        "--long-period",
                        "--resumable",
                    ]
                ),
                4,
            )
        self.assertFalse(out.getvalue())
        self.assertNotIn("hidden-test-value", err.getvalue())
        cursor = json.loads(err.getvalue())["cursor"]
        self.assertEqual(cursor, first["cursor"])
        self.excluded.clear()
        self.session.uid.side_effect = self.transport
        page = self.resume(cursor=cursor)
        self.assertEqual(len(page["messages"]), 1)
        self.assertFalse(page["more"] or self.bodies)

    def test_recipient_error_categories(self):
        target = self.target
        samples = {
            "duplicate_field": "To: "
            + target
            + "\r\nTo: hidden-test-value@example.org",
            "comment": "To: " + target + " (hidden-test-value)",
            "group_syntax": "To: Team: " + target + ";",
            "direct_utf8": "To: Иван <" + target + ">",
            "invalid_bytes": b"To: bad\xff <hidden-test-value@example.org>",
            "unclosed_quote": "To: " + target + ', "hidden-test-value',
            "item_limit": "To: " + ("x" * 2049),
            "list_limit": "To: " + ",".join([target] * 101),
            "empty_item": "To: " + target + ",",
            "repeated_address": 'To: "' + target + '" <' + target + ">",
            "multiple_at": 'To: "hidden-test-value@example.org" <' + target + ">",
            "encoded_at": "To: =?utf-8?q?hidden-test-value=40example.org?= <"
            + target
            + ">",
            "mailbox": "To: " + target + ", hidden-test-value",
            "control": "To: \x01hidden-test-value",
            "escape": r"To: hidden-test-value\test",
        }
        items = {
            i: self.sample(s)
            if isinstance(s, str)
            else s + b"\r\n" + self.message("test")
            for i, s in enumerate(samples.values(), 1)
        }
        self.fake(items)
        for flags in ([], ["--fast-to"]):
            result = self.call(
                "search",
                "--config",
                "-",
                "--diagnostics",
                *flags,
                data={"to": target},
                expected=6,
            )
            self.assertEqual(result["recipient_errors"], dict.fromkeys(samples, 1))
            self.assertEqual(result["diagnostics"]["invalid_recipient"], len(samples))
            self.assertEqual(len(result["errors"]), len(samples))
            self.assertFalse(result["messages"])
        self.assertNotIn("recipient_errors", self.search(to=target, expected=6))
        self.assertFalse(self.bodies)
        for c in self.session.uid.call_args_list:
            if c.args[0] == "fetch":
                self.assertIn("IN-REPLY-TO TO)]", c.args[2])

    def test_first_reason_only_and_clean_page(self):
        self.fake(
            {
                1: self.sample("To: " + self.target + "\r\nCc: broken"),
                2: self.sample("To: group: hidden-test-value;\r\nCc: broken"),
            }
        )
        self.assertNotIn("recipient_errors", self.fast("--diagnostics", subject="none"))
        page = self.fast("--diagnostics", include_cc=True, expected=6)
        self.assertEqual(page["recipient_errors"], {"mailbox": 1, "group_syntax": 1})
        self.assertFalse(page["messages"])
        self.assertEqual(page["diagnostics"]["invalid_recipient"], 2)
        self.assertFalse(self.bodies)

    @staticmethod
    def encoded_name(name, addr="person@example.org"):
        from base64 import b64encode

        value = b64encode(name.encode()).decode()
        return f"=?utf-8?B?{value}?= <{addr}>"

    def test_confirmed_repeat(self):
        names = [
            f"Иван ({self.target})",
            f"Иван <{self.target}>",
            f"Иван {self.target}",
            self.target,
            f"Иван ({self.target.upper()})",
            f"'{self.target}'",
        ]
        for name in names:
            field = self.encoded_name(name)
            with self.subTest(name=name):
                self.fake({1: self.sample("To: " + field)})
                rows = self.search(to=self.target)["messages"]
                self.assertEqual([r["matched_recipient"] for r in rows], ["to"])
                self.assertEqual(self.fast("--diagnostics")["messages"], rows)
                self.assertNotIn(self.target, str(rows))
                self.assertFalse(self.search(to="other@example.org")["messages"])
        self.assertFalse(self.bodies)

    def test_disagree_or_ambiguous_never_matches(self):
        target = self.target
        for label in (
            "Иван <other@example.org>",
            "x" + target,
            target + ".test",
            target + " " + target,
            "Иван\u202e " + target,
            "Иван\r\n " + target,
            "Иван, " + target,
            "Имя @ Отдел",
            "Кто <" + target + "> ещё",
            "Кто (hidden-test-value@example.org)",
        ):
            bad = self.encoded_name(label)
            self.fake(
                {
                    1: self.sample("To: " + target + ", " + bad),
                    2: self.sample("To: " + target + "\r\nCc: " + bad),
                    3: self.sample("To: " + bad),
                }
            )
            for flags in ([], ["--fast-to"]):
                result = self.call(
                    "search",
                    "--config",
                    "-",
                    "--diagnostics",
                    *flags,
                    data={"to": target, "include_cc": True},
                    expected=6,
                )
                self.assertFalse(result["messages"])
                self.assertEqual(result["diagnostics"]["invalid_recipient"], 3)
                self.assertEqual(sum(result["recipient_errors"].values()), 3)
            self.assertFalse(self.bodies)

    def test_folded_encoded_repeat_and_limits(self):
        target = self.target
        q = "=?UTF-8?Q?Example_=28person=40example.org=29?="
        folded = q + "\r\n <" + target + ">"
        self.fake(
            {
                1: self.sample("To: other@example.org\r\nCc: " + folded),
                2: self.sample("To: " + folded + ",\r\n hidden-test-value@example.org"),
                3: self.sample("To: " + folded + "\r\nTo: " + target),
                4: self.sample("To: " + folded + ", bad"),
                5: self.sample("To: " + q),
                6: self.sample(
                    "To: " + q.replace("UTF-8", "unknown") + " <" + target + ">"
                ),
            }
        )
        out = self.fast("--diagnostics", expected=6, include_cc=True)
        self.assertEqual(
            [r["matched_recipient"] for r in out["messages"]], ["to", "cc"]
        )
        self.assertEqual(len(out["errors"]), 4)
        self.assertFalse(self.bodies)

    def test_quoted_words_and_from_remains_strict(self):
        from agent_mail.inbox import parse_headers, sender_address

        name, tail = self.encoded_name("Иван (" + self.target + ")").split(" ", 1)
        quoted = '"' + name + '" ' + tail
        wrong = self.encoded_name("Иван (hidden-test-value@example.org)").split(" ", 1)[
            0
        ]
        conflict = '"' + wrong + '" ' + tail
        self.fake(
            {
                1: self.sample("To: " + quoted),
                2: self.sample("To: other@example.org\r\nCc: " + quoted),
                3: self.sample("To: " + quoted + "\r\nCc: " + quoted),
            }
        )
        for copies, expected in ((False, ["to", "to"]), (True, ["both", "cc", "to"])):
            local = self.call(
                "search",
                "--config",
                "-",
                "--diagnostics",
                data={"to": self.target, "include_cc": copies},
            )
            fast = self.fast("--diagnostics", include_cc=copies)
            self.assertEqual(
                [r["matched_recipient"] for r in local["messages"]], expected
            )
            self.assertEqual(local["messages"], fast["messages"])
            for page in (local, fast):
                self.assertNotIn("recipient_errors", page)
                self.assertNotIn(self.target, str(page))
        self.fake(
            {
                1: self.sample("To: " + quoted + "\r\nCc: " + conflict),
                2: self.sample("To: " + quoted + ", " + conflict),
            }
        )
        for flags in ([], ["--fast-to"]):
            page = self.call(
                "search",
                "--config",
                "-",
                "--diagnostics",
                *flags,
                data={"to": self.target, "include_cc": True},
                expected=6,
            )
            self.assertFalse(page["messages"])
            self.assertEqual(page["recipient_errors"], {"encoded_at": 2})
        self.assertFalse(self.bodies)
        raw = ("From: " + quoted + "\r\n\r\n").encode()
        self.assertEqual(sender_address(parse_headers(raw)), "")

    def test_error_details_stay_off_cursor(self):
        self.fake(
            {
                1: self.sample("To: " + self.target),
                34: self.sample(
                    "To: " + self.encoded_name("hidden-test-value@example.org")
                ),
            }
        )
        page = self.call(
            "search",
            "--config",
            "-",
            "--diagnostics",
            data={"to": self.target},
            expected=6,
        )
        self.assertTrue(page["more"])
        self.assertEqual(page["recipient_errors"], {"encoded_at": 1})
        self.assertNotIn("encoded_at", page["cursor"])
        self.assertFalse((self.path.parents[1] / "receipts.sqlite3").exists())
        self.assertFalse((self.path.parents[1] / "drafts.sqlite3").exists())

    def test_parentheses_bind_whole_repeated_address(self):
        def wire(label):
            name, tail = self.encoded_name(label).split(" ", 1)
            return '"' + name + '" ' + tail

        target = self.target
        examples = [
            f"Иван({target})",
            f"({target.upper()}) Иван",
            f"Иван, отдел ({target}) — проект",
            f"'Иван ({target})'",
            f"Иван ({target}) (группа)",
            f"Иван ({target}) / Отдел",
        ]
        for label in examples:
            with self.subTest(label=label):
                field = wire(label)
                self.fake(
                    {
                        1: self.sample("To: " + field),
                        2: self.sample("To: other@example.org\r\nCc: " + field),
                    }
                )
                for copies in (False, True):
                    expected = ["cc", "to"] if copies else ["to"]
                    page = self.search(to=target, include_cc=copies)
                    self.assertEqual(
                        [r["matched_recipient"] for r in page["messages"]], expected
                    )
                    self.assertEqual(
                        page["messages"],
                        self.fast("--diagnostics", include_cc=copies)["messages"],
                    )
                    self.assertNotIn(target, str(page))
                self.assertFalse(self.search(to="different@example.org")["messages"])
                self.assertFalse(self.bodies)

    def test_parentheses_do_not_hide_another_mailbox(self):
        target = self.target
        for label in (
            f"({target}) other@example.org",
            f"({target})\u202e",
            f"({target})\r\n",
            f"({target}.test) Иван",
            f"(x{target}) Иван",
            f"({target}) ({target})",
            f"({target}) =?bad",
            f"({target})\u200b",
            "(hidden-test-value@example.org) Иван",
        ):
            name, tail = self.encoded_name(label).split(" ", 1)
            bad = '"' + name + '" ' + tail
            self.fake(
                {
                    1: self.sample("To: " + target + ", " + bad),
                    2: self.sample("To: " + target + "\r\nCc: " + bad),
                }
            )
            for flags in ([], ["--fast-to"]):
                out = self.call(
                    "search",
                    "--config",
                    "-",
                    "--diagnostics",
                    *flags,
                    data={"to": target, "include_cc": True},
                    expected=6,
                )
                self.assertFalse(out["messages"])
                self.assertEqual(out["diagnostics"]["invalid_recipient"], 2)
                self.assertFalse(self.bodies)
