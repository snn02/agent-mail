"""Read-only pre-publication check for a separately approved release."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

REPO = "snn02/agent-mail"
API = f"repos/{REPO}"
ZIP = "agent-mail-windows-x64.zip"
SUMS = "SHA256SUMS.txt"


def require(condition):
    if not condition:
        raise ValueError


def run(*args, output=subprocess.PIPE):
    return subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.PIPE,
        check=True,
        timeout=120,
    ).stdout


def snapshot(tag, commit):
    ref = f"refs/tags/{tag}"
    require(run("git", "cat-file", "-t", ref).strip() == b"tag")
    local = run("git", "rev-parse", "--verify", ref).strip().decode("ascii")
    require(re.fullmatch("[a-f0-9]{40}", local))
    require(
        run("git", "rev-parse", "--verify", ref + "^{commit}").strip()
        == commit.encode()
    )
    remote = json.loads(run("gh", "api", f"{API}/git/ref/tags/{tag}"))
    require(
        remote["ref"] == ref
        and remote["object"]["type"] == "tag"
        and remote["object"]["sha"] == local
    )
    obj = json.loads(run("gh", "api", f"{API}/git/tags/{local}"))
    require(
        obj["tag"] == tag
        and obj["object"]["type"] == "commit"
        and obj["object"]["sha"] == commit
    )
    info = json.loads(
        run(
            "gh",
            "release",
            "view",
            tag,
            "--repo",
            REPO,
            "--json",
            "tagName,isDraft,isPrerelease,assets",
        )
    )
    require(
        info["tagName"] == tag
        and info["isDraft"] is True
        and info["isPrerelease"] is False
    )
    assets = info["assets"]
    require(isinstance(assets, list) and len(assets) == 2)
    result = {}
    for asset in assets:
        name = asset["name"]
        size = asset["size"]
        require(
            name in (ZIP, SUMS) and name not in result and asset["state"] == "uploaded"
        )
        require(type(size) is int and 0 < size <= (100 << 20 if name == ZIP else 1024))
        match = re.fullmatch(
            r"https://api\.github\.com/" + API + r"/releases/assets/([1-9][0-9]{0,19})",
            asset["apiUrl"],
        )
        require(match)
        result[name] = (match[1], size)
    require(result[ZIP][0] != result[SUMS][0])
    return local, result


def verify(tag, commit, zip_hash, sums_hash, approved):
    require(
        approved is True
        and re.fullmatch(
            r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", tag
        )
    )
    require(re.fullmatch("[0-9a-f]{40}", commit))
    for value in (zip_hash, sums_hash):
        require(re.fullmatch("[0-9a-f]{64}", value))
    before = snapshot(tag, commit)
    with tempfile.TemporaryDirectory(prefix="agent-mail-verify-") as directory:
        for name, digest in ((ZIP, zip_hash), (SUMS, sums_hash)):
            asset_id, size = before[1][name]
            path = Path(directory) / name
            with path.open("xb") as output:
                run(
                    "gh",
                    "api",
                    f"{API}/releases/assets/{asset_id}",
                    "-H",
                    "Accept: application/octet-stream",
                    output=output,
                )
            require(path.stat().st_size == size)
            with path.open("rb") as stream:
                require(hashlib.file_digest(stream, "sha256").hexdigest() == digest)
        line = f"{zip_hash}  {ZIP}".encode("ascii")
        require((Path(directory) / SUMS).read_bytes() in (line + b"\n", line + b"\r\n"))
        require(before == snapshot(tag, commit))


def main(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    for name in ("tag", "commit", "zip-sha256", "sums-sha256"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--approved", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        verify(args.tag, args.commit, args.zip_sha256, args.sums_sha256, args.approved)
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        subprocess.SubprocessError,
        RecursionError,
    ):
        raise SystemExit("Draft verification failed. Stop publication.") from None
    print("Draft verified. Nothing published.")


if __name__ == "__main__":
    main()
