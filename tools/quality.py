"""Offline checks for tracked files. Never echo matching contents."""

import ast
import re
import subprocess
import sys
from pathlib import Path

import yaml


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def suspicious(name, data):
    return re.search(
        r"(?i)(^|/)\.env|(\.eml|\.local\.json|\.sqlite\d*|\.db|\.pem|\.pfx|\.key|\.log)$",
        name,
    ) or re.search(
        rb"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[\w]{40,}|AKIA[A-Z0-9]{16}|(?i:password|api_key|token)['\"]?\s*[:=]\s*['\"][^'\"]{12,}['\"]",
        data,
    )


def main():
    require(suspicious("file", b"ghp_" + b"A" * 36), "token detector")
    sample = b'{"password": "' + b"x" * 20 + b'"}'
    require(suspicious("config.json", sample), "JSON secret detector")
    require(suspicious("test.local.json", b""), "profile detector")
    files = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    for name in filter(None, files):
        path = Path(name)
        require(not path.is_symlink() and path.is_file(), "Unexpected tracked entry")
        data = path.read_bytes()
        require(not suspicious(name, data), "Possible sensitive data in tracked files")
        if name.startswith("agent_mail/") or name == "main.py":
            for node in ast.walk(ast.parse(data)):
                if isinstance(node, ast.ImportFrom):
                    modules = [] if node.level else [node.module]
                elif isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                else:
                    continue
                require(
                    all(
                        m.split(".")[0] in sys.stdlib_module_names | {"agent_mail"}
                        for m in modules
                    ),
                    "Unexpected runtime dependency",
                )
        if name.endswith((".yaml", ".yml")):
            yaml.safe_load(data)

    skill = Path("skills/agent-mail")
    header, meta, body = (
        (skill / "SKILL.md").read_text(encoding="utf-8").split("---", 2)
    )
    config = yaml.safe_load(meta)
    require(
        not header
        and config["name"] == skill.name
        and config["description"]
        and body.strip(),
        "Invalid skill",
    )
    ui = yaml.safe_load((skill / "agents/openai.yaml").read_bytes())["interface"]
    require(
        ui["display_name"]
        and ui["short_description"]
        and "$agent-mail" in ui["default_prompt"],
        "Invalid skill interface",
    )
    print("Tracked files, runtime imports, YAML and skill passed")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Invalid repository data") from None
