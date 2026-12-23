import base64
import unittest
import test_contract
from agent_mail import drafts
from agent_mail.settings import account, Problem


class DraftTest(unittest.TestCase):
    setUp = test_contract.ContractTest.setUp
    use_profile = test_contract.ContractTest.use_profile
    call = test_contract.ContractTest.call

    def enabled(self, folder="Drafts"):
        self.use_profile(
            mode="drafts",
            smtp=None,
            policy={"allow_history": True, "draft_folder": folder},
        )
        return account("test")

    def test_rights(self):
        for profile in (
            {},
            {"mode": "full"},
            {"mode": "drafts"},
            {"mode": "full", "policy": {"allow_history": True}},
            {
                "mode": "read-only",
                "policy": {"allow_history": True, "draft_folder": "Drafts"},
            },
        ):
            self.use_profile(**profile)
            self.assertFalse(self.call("doctor", "--drafts")["drafts"])
            with self.assertRaises(Problem):
                drafts.destination(self.session, account("test"))
        self.session.list.assert_not_called()
        for bad in ("INBOX", "*", "D%", "&", "bad\n", 1):
            self.enabled_invalid(bad)
        self.enabled()
        self.assertNotIn("drafts", self.call("doctor"))
        info = self.call("doctor", "--drafts", "--history")
        self.assertTrue(info["history"] and info["drafts"])
        self.assertFalse(info["send"])
        self.call("preview", "--config", "-", data={"folder": "Drafts"}, expected=2)
        self.call("send", "--draft", "-", "--confirm", data={}, expected=2)
        self.use_profile(
            mode="full", policy={"allow_history": True, "draft_folder": "Drafts"}
        )
        info = self.call("doctor", "--drafts")
        self.assertTrue(info["drafts"] and info["send"])
        self.imap.assert_not_called()
        self.password.assert_not_called()
        self.smtp.assert_not_called()

    def enabled_invalid(self, bad):
        self.use_profile(
            mode="drafts", policy={"allow_history": True, "draft_folder": bad}
        )
        self.call("doctor", "--drafts", expected=2)

    def test_exact_destination(self):
        name = (
            "Mail/&"
            + base64.b64encode("Черновики".encode("utf-16-be"))
            .decode()
            .rstrip("=")
            .replace("/", ",")
            + "-"
        )
        entry = b'(\\HasNoChildren \\Drafts) "/" "' + name.encode() + b'"'
        profile = self.enabled(name)
        for data in (
            [None],
            [entry, entry],
            [entry.replace(b"Drafts", b"Sent")],
            [entry + b"other"],
            [entry.replace(b"Drafts", b"Drafts \\Noselect")],
            [entry.replace(b"Mail", b"Hidden")],
        ):
            self.session.list.return_value = "OK", data
            with self.assertRaises(Problem):
                drafts.destination(self.session, profile)
        self.session.select.assert_not_called()
        self.session.list.return_value = "OK", [entry]
        self.session.select.side_effect = [("NO", [b"private"]), ("OK", [b"0"])]
        with self.assertRaises(Problem):
            drafts.destination(self.session, profile)
        self.assertEqual(drafts.destination(self.session, profile), 100)
        self.session.list.assert_called_with('""', f'"{name}"')
        self.session.select.assert_called_with(f'"{name}"', readonly=True)
        self.session.create.assert_not_called()
        self.session.append.assert_not_called()
