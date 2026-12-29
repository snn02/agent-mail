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
