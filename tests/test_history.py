import base64
import test_contract
import unittest
from datetime import date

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
