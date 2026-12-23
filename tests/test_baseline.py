import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class BaselineTests(unittest.TestCase):
    def test_pins(self):
        path = Path(__file__).resolve().parents[1] / "tools/verify_package.py"
        spec = importlib.util.spec_from_file_location("verify_package", path)
        verify = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(verify)
        with (
            tempfile.TemporaryDirectory() as name,
            patch.object(verify.urllib.request, "urlopen", side_effect=AssertionError),
        ):
            folder = Path(name)
            with self.assertRaisesRegex(SystemExit, "Outdated"):
                verify.previous_release(folder, "v0.0.0")
            for pin in (verify.BASELINE, verify.PRE_DRAFTS):
                (folder / f"agent-mail-{pin[0]}.zip").write_bytes(b"corrupt")
                with self.assertRaisesRegex(SystemExit, "SHA-256"):
                    verify.pinned_release(folder, pin)
