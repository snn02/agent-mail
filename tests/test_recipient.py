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
    transport = test_history.HistoryCLI.transport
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
