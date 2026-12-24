"""Local Git content inspection. Only filenames and risk categories are reported."""

from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
DENIED_PARTS = {
    ".venv",
    "__pycache__",
    "node_modules",
    "temp",
    "data",
    "knowledge",
    "logs",
    ".pytest_cache",
    ".DS_Store",
    "dl_builtin_trae_work",
}
SENSITIVE = re.compile(
    r"(?:\.sqlite3?|\.db)(?:-\w+)?$|\.(?:p12|pfx|key|pem|pyc|log|bundle|har)$|^\.cagent-dev\.toml$|^(?:issuer|pair|product)-index\.json$",
    re.IGNORECASE,
)
PATTERNS = {
    "private key": rb"-----BEGIN (?:EC |OPENSSH |RSA |DSA )?PRIVATE KEY-----",
    "access token": rb"\b(?:sk-[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{24,}|github_pat_[A-Za-z0-9_]{40,}|AKIA[A-Z0-9]{16}|xox[baprs]-[a-zA-Z0-9-]{24,})\b",
    "personal path": rb"(?:/Users/|/home/)[A-Za-z0-9_.-]+/",
    "windows checkout": rb"(?i)\b[a-z]:[\\/]+(?:projects|work)[\\/]+[a-z0-9_.-]+",
    "private contact": rb"(?i)\b[\w.+-]+@(?:gmail\.com|outlook\.com|yahoo\.com|hotmail\.com|qq\.com|icloud\.com|163\.com|foxmail\.com)\b",
    "embedded credential": rb"""(?im)^\s*(?:api_key|password|access_token|client_secret|jwt_secret_key)\s*=\s*['"][A-Za-z0-9_+./=-]{20,}['"]\s*$""",
}
RULES = {name: re.compile(expr) for name, expr in PATTERNS.items()}


def classify(file, data):
    p = PurePosixPath(file)
    if (
        DENIED_PARTS.intersection(p.parts)
        or SENSITIVE.search(p.name)
        or (p.name.startswith(".env") and not p.name.endswith(".example"))
    ):
        yield "private path or local output"
    if b"\0" in data[:8192]:
        return
    for name, rule in RULES.items():
        if rule.search(data):
            yield name


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", default="HEAD", help="local revision to inspect")
    parser.add_argument(
        "--history", action="store_true", help="also inspect prior reachable versions"
    )
    args = parser.parse_args()
    tip = (
        git("rev-parse", "--verify", "--end-of-options", args.tree + "^{commit}")
        .decode()
        .strip()
    )
    commits = git("rev-list", tip).decode().splitlines() if args.history else [tip]
    seen = set()
    findings = set()
    binary = set()
    with subprocess.Popen(
        ["git", "cat-file", "--batch"],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as stream:
        for commit in commits:
            for entry in git("ls-tree", "-r", "-z", commit).split(b"\0"):
                if not entry:
                    continue
                meta, name = entry.split(b"\t", 1)
                mode, kind, oid = meta.split()
                file = name.decode()
                if kind != b"blob" or mode == b"120000":
                    findings.add((file, "external reference"))
                    continue
                if (file, oid) in seen:
                    continue
                seen.add((file, oid))
                stream.stdin.write(oid + b"\n")
                stream.stdin.flush()
                size = int(stream.stdout.readline().split()[-1])
                data = stream.stdout.read(size)
                if stream.stdout.read(1) != b"\n":
                    raise RuntimeError("incomplete object")
                if b"\0" in data[:8192]:
                    binary.add(file)
                findings.update((file, rule) for rule in classify(file, data))
        stream.stdin.close()
        if stream.wait() != 0:
            raise SystemExit("Git read failed")
    for file, rule in sorted(findings):
        print(rule, file)
    print(
        f"commits={len(commits)} file_versions={len(seen)} binary_for_manual_review={len(binary)} findings={len(findings)}"
    )
    if findings:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
