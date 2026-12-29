import hashlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "verify_package", Path(__file__).resolve().parents[1] / "tools/verify_package.py"
)
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


class BaselineTests(unittest.TestCase):
    def test_incomplete_package_checks(self):
        path = Path(__file__).resolve().parents[1] / "tools/package_suites.py"
        spec = importlib.util.spec_from_file_location("package_suites", path)
        suites = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(suites)
        self.assertTrue(
            {
                "test_guide",
                "test_attachments",
                "test_sender",
                "test_history",
                "test_search",
                "test_recipient",
                "test_summary",
                "test_summary_process",
                "test_mixed",
                "test_manual_reply",
            }
            <= set(suites.SUITES)
        )
        runner = unittest.TextTestRunner(stream=io.StringIO())

        def skipped():
            raise unittest.SkipTest("fixture")

        for cases in ([], [skipped], [lambda: self.fail("fixture")]):
            suite = unittest.TestSuite(
                unittest.FunctionTestCase(case) for case in cases
            )
            with self.assertRaises(SystemExit):
                suites.run_suite("fixture", suite, runner)

        class FailingCase(unittest.TestCase):
            @unittest.expectedFailure
            def runTest(self):
                self.fail("fixture")

        with self.assertRaises(SystemExit):
            suites.run_suite(
                "expected failure", unittest.TestSuite([FailingCase()]), runner
            )
        suite = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
        with patch.object(runner, "run", return_value=unittest.TestResult()):
            with self.assertRaises(SystemExit):
                suites.run_suite("partial", suite, runner)

    def test_upgrade_versions(self):
        self.assertEqual(
            package.BASELINE,
            (
                "v1.14.0",
                "agent-mail-windows-x64.zip",
                "27552f3c179c3a5c9bd57b46916aef5ca0c5008493f01e53e324a47bb52ad907",
            ),
        )
        self.assertEqual(package.PRE_DRAFTS[0], "v1.4.0")
        with patch("urllib.request.urlopen", side_effect=AssertionError):
            with self.assertRaisesRegex(SystemExit, "Outdated"):
                package.previous_release(Path("."), "v1.13.0")

    def test_bad_version_or_stale_pin_stops_before_download(self):
        with patch("urllib.request.urlopen") as download:
            with self.assertRaisesRegex(SystemExit, "Outdated"):
                package.previous_release(Path("."))
            with self.assertRaises(SystemExit):
                package.previous_release(Path("."), "")
            with self.assertRaises(SystemExit):
                package.previous_release(Path("."), "v999.0.0")
            with (
                patch.object(package, "BASELINE", ("latest", "x", "bad")),
                self.assertRaises(SystemExit),
            ):
                package.previous_release(Path("."), "latest")
            download.assert_not_called()

    def test_reject_modified_download_retry_and_cache(self):
        payload = b"synthetic"
        pin = ("v1.0.0", "fixture.zip", hashlib.sha256(payload).hexdigest())
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(package, "BASELINE", pin),
            patch(
                "urllib.request.urlopen",
                side_effect=[io.BytesIO(b"bad"), io.BytesIO(payload)],
            ) as download,
        ):
            folder = Path(root)
            with self.assertRaises(SystemExit):
                package.previous_release(folder, "v1.0.0")
            self.assertFalse(list(folder.iterdir()))
            path, version = package.previous_release(folder, "v1.0.0")
            self.assertEqual(version, "1.0.0")
            self.assertEqual(path.read_bytes(), payload)
            path.write_bytes(b"bad")
            with self.assertRaises(SystemExit):
                package.previous_release(folder, "v1.0.0")
            self.assertEqual(download.call_count, 2)

    def test_both_cached_archives_are_pinned(self):
        with (
            tempfile.TemporaryDirectory() as name,
            patch("urllib.request.urlopen", side_effect=AssertionError),
        ):
            folder = Path(name)
            for pin in (package.BASELINE, package.PRE_DRAFTS):
                (folder / f"agent-mail-{pin[0]}.zip").write_bytes(b"corrupt")
                with self.assertRaisesRegex(SystemExit, "SHA-256"):
                    package.pinned_release(folder, pin)

    def test_offline_examples(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "tools/test-examples.ps1").read_text(encoding="utf-8")
        text = "\n".join(
            (root / name).read_text(encoding="utf-8")
            for name in ("README.md", "CLI.md")
        )

        def verify(value):
            package.verify_docs(
                value,
                {
                    "skills/agent-mail/SKILL.md",
                    "examples/draft-files.json",
                    "CLI.md",
                    "docs/user-guide/folders.md",
                    "docs/user-guide/safety.md",
                    "docs/user-guide/scenarios.md",
                    "docs/user-guide/README.md",
                    "docs/user-guide/profiles.md",
                },
                {
                    "docs/history.md",
                    "docs/sender.md",
                    "docs/architecture/adr/0008-recipient.md",
                    "docs/drafts.md",
                    "docs/ci.md",
                    "docs/architecture/adr/0005-check-drafts.md",
                },
                script,
            )

        verify(text)
        for broken in (
            text.replace("skills/agent-mail/SKILL.md", "missing.md"),
            text.replace("blob/main/docs/history.md", "blob/main/missing.md"),
            text.replace("& $mail check", "agent-mail check"),
            text.replace("& $mail folders", r'& ".\agent-mail.cmd" folders'),
            text.replace("& $mail folders", '& "agent-mail.cmd" folders'),
            text.replace("& $mail folders", "./agent-mail.cmd folders"),
            text.replace("& $mail folders", "& '$PWD/agent-mail.exe' folders"),
            text.replace("& $mail --version", "& $mail --broken"),
            text.replace("& $mail folders", r".\agent-mail.cmd folders"),
        ):
            with self.assertRaises(SystemExit):
                verify(broken)
