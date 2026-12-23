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
