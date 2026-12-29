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
