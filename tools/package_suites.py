"""Run required offline suites against the installed ZIP, never the source tree."""

from pathlib import Path
import sys
import unittest


SUITES = (
    "test_guide",
    "test_attachments",
    "test_sender",
    "test_mixed",
    "test_history",
    "test_search",
    "test_recipient",
    "test_summary",
    "test_summary_process",
    "test_manual_reply",
)


def run_suite(name, suite, runner):
    count = suite.countTestCases()
    if not count:
        raise SystemExit(f"Empty suite: {name}")
    result = runner.run(suite)
    if (
        not result.wasSuccessful()
        or result.skipped
        or result.expectedFailures
        or result.testsRun != count
    ):
        raise SystemExit(f"Incomplete or failed suite: {name}")
    print(f"{name}: {count} passed")


if __name__ == "__main__":
    import agent_mail

    runtime = Path(sys.executable).resolve().parent
    if Path(agent_mail.__file__).resolve().parent != runtime / "agent_mail":
        raise SystemExit("Expected the embedded client")
    for name in SUITES:
        loader = unittest.TestLoader()
        suite = loader.discover("tests", pattern=name + ".py")
        run_suite(name, suite, unittest.TextTestRunner())
