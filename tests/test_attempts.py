"""Run independent CLI processes against one test journal, without sockets."""

import json
from pathlib import Path
import subprocess
import sys
import unittest
import agent_mail
from agent_mail.settings import home
import test_create


CHILD = """
import os,sys,tempfile
from pathlib import Path
sys.path[:0]=sys.argv[1:3]
from test_create import CreateTest
from agent_mail.cli import main
base=os.environ["LOCALAPPDATA"]
project=Path.cwd()
tempfile.tempdir=str(project)
case=CreateTest()
try:
    case.setUp()
    case.sample()
    os.environ["LOCALAPPDATA"]=base
    os.chdir(project)
    def attempt(*args):
        with open("attempt","ab") as out:
            out.write(b"1")
        if sys.argv[3]=="crash":
            os._exit(15)
        return sys.argv[3],[b"sensitive"]
    case.session.append.side_effect=attempt
    code=main(["draft","create","--account","test","--confirm","--input","-"])
    case.smtp.assert_not_called()
    case.session.store.assert_not_called()
    raise SystemExit(code)
finally:
    case.doCleanups()
"""


class Processes(unittest.TestCase):
    def test_create_parallel(self):
        case = test_create.CreateTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        data = case.sample()
        from agent_mail.operations import reserve

        # Simulate an existing user journal. First-time schema creation is
        # covered separately by the simultaneous reserve() test.
        reserve("f" * 32, "1" * 64, "2" * 64, 100)
        args = [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            "-c",
            CHILD,
            str(Path(agent_mail.__file__).resolve().parents[1]),
            str(Path(__file__).resolve().parent),
        ]
        for idx, (mode, code, state) in enumerate(
            (("crash", 5, "unknown"), ("OK", 0, "saved"), ("NO", 4, "refused"))
        ):
            key = f"{idx:032x}"
            projects = [home().parent / (mode + suffix) for suffix in ("A", "B")]
            for project in projects:
                project.mkdir()
            request = case.confirmed(data | {"key": key})
            payload = json.dumps(request).encode()
            pipes = dict(
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            with (
                subprocess.Popen([*args, mode], cwd=projects[0], **pipes) as a,
                subprocess.Popen([*args, mode], cwd=projects[1], **pipes) as b,
            ):
                for p in (a, b):
                    p.stdin.write(payload)
                    p.stdin.close()
                for p in (a, b):
                    p.wait(timeout=30)
                self.assertEqual(
                    sum(p.returncode == 15 for p in (a, b)), int(mode == "crash")
                )
                for p in (a, b):
                    self.assertIn(p.returncode, (code, 5, 15))
            retry = subprocess.run(
                [*args, "OK"],
                cwd=projects[1],
                input=payload,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(retry.returncode, code)
            self.assertEqual(retry.stdout if code else retry.stderr, b"")
            output = retry.stderr if code else retry.stdout
            self.assertEqual(json.loads(output)["state"], state)
            for value in (b"sensitive", b"example.org", b"hidden-test-value"):
                self.assertNotIn(value, output)
            self.assertEqual(case.draft("status", {"key": key}), {"state": state})
            self.assertEqual(
                [
                    (p / "attempt").read_bytes()
                    for p in projects
                    if (p / "attempt").exists()
                ],
                [b"1"],
            )
