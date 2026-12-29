import hashlib
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
import importlib.util

spec = importlib.util.spec_from_file_location(
    "verify_draft", Path(__file__).resolve().parents[1] / "tools/verify_draft.py"
)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Draft(unittest.TestCase):
    def setUp(self):
        self.tag = "v1.2.3"
        self.commit = "a" * 40
        self.local = "b" * 40
        self.kind = b"tag"
        self.zip = b"synthetic"
        self.sums = f"{sha(self.zip)}  {check.ZIP}\r\n".encode()
        self.ref = {
            "ref": "refs/tags/" + self.tag,
            "object": {"type": "tag", "sha": self.local},
        }
        self.obj = {"tag": self.tag, "object": {"type": "commit", "sha": self.commit}}
        self.assets = [
            {
                "name": name,
                "size": len(data),
                "state": "uploaded",
                "apiUrl": f"https://api.github.com/{check.API}/releases/assets/{i}",
            }
            for i, (name, data) in enumerate(
                ((check.ZIP, self.zip), (check.SUMS, self.sums)), 1
            )
        ]
        self.info = {
            "tagName": self.tag,
            "isDraft": True,
            "isPrerelease": False,
            "assets": self.assets,
        }
        self.downloads = []
        self.args = [
            "--tag",
            self.tag,
            "--commit",
            self.commit,
            "--zip-sha256",
            sha(self.zip),
            "--sums-sha256",
            sha(self.sums),
            "--approved",
        ]
        self.process = self.enterContext(
            patch.object(check.subprocess, "run", side_effect=self.run_command)
        )

    def run_command(self, args, *, stdin, stdout, stderr, check: bool, timeout):
        self.assertTrue(
            check
            and timeout
            and stdin == subprocess.DEVNULL
            and stderr == subprocess.PIPE
        )
        if args[:2] == ("git", "cat-file"):
            data = self.kind
        elif args[:2] == ("git", "rev-parse"):
            data = (
                self.commit if args[-1].endswith("^{commit}") else self.local
            ).encode()
        elif args[:3] == ("gh", "release", "view"):
            data = json.dumps(self.info).encode()
        else:
            self.assertEqual(args[:2], ("gh", "api"))
            if "/releases/assets/" in args[2]:
                path = Path(stdout.name)
                self.downloads.append(path)
                stdout.write(self.zip if args[2].endswith("/1") else self.sums)
                data = None
            else:
                data = json.dumps(self.ref if "/ref/" in args[2] else self.obj).encode()
        return subprocess.CompletedProcess(args, 0, data)

    def rejected(self):
        with self.assertRaisesRegex(SystemExit, "Draft verification failed"):
            check.main(self.args)

    def test_exact_fresh(self):
        for _ in range(2):
            with redirect_stdout(io.StringIO()) as out:
                check.main(self.args)
            self.assertIn("verified", out.getvalue())
        self.assertEqual(len(self.downloads), 4)
        self.assertEqual(len({p.parent for p in self.downloads}), 2)
        self.assertFalse(any(p.exists() for p in self.downloads))

    def test_approval_and_input(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            check.main(self.args[:-1])
        self.args[1] = "../outside"
        self.rejected()
        self.process.assert_not_called()

    def test_tags_and_release(self):
        self.kind = b"commit"
        self.rejected()
        self.kind = b"tag"
        for obj, key, value in (
            (self.obj["object"], "sha", "f" * 40),
            (self.ref["object"], "type", "commit"),
            (self.info, "isDraft", False),
            (self.info, "isPrerelease", True),
            (self.assets[0], "name", "other"),
            (self.assets[1], "state", "new"),
            (self.assets[1], "apiUrl", "https://example.org/1"),
        ):
            with patch.dict(obj, {key: value}):
                self.rejected()
        self.assets.append(self.assets[0])
        self.rejected()
        self.assertFalse(self.downloads)

    def test_corruption_and_manifest(self):
        self.zip = b"tampering"
        self.rejected()
        self.zip = b"synthetic"
        self.sums = self.sums.replace(b"agent", b"wrong")
        self.rejected()
        self.args[-2] = sha(self.sums)
        self.rejected()
        self.sums = b""
        self.rejected()

    def test_access_denied_and_partial(self):
        self.process.side_effect = subprocess.CalledProcessError(1, "hidden-test-value")
        self.rejected()

        def partial(*args, **kw):
            result = self.run_command(*args, **kw)
            if self.downloads:
                raise subprocess.TimeoutExpired("hidden-test-value", 120)
            return result

        self.process.side_effect = partial
        self.rejected()
        self.assertFalse(self.downloads[0].exists())

    def test_changed_draft(self):
        def changed(*args, **kw):
            result = self.run_command(*args, **kw)
            if self.downloads:
                self.info["isDraft"] = False
            return result

        self.process.side_effect = changed
        self.rejected()
