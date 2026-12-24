"""Check local Markdown destinations, static HTML links and anchors without network I/O."""

from __future__ import annotations

import argparse
import re
from collections import Counter
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DOCS = {".md", ".html", ".htm"}
# These paths are served by the application, not checked-in files.
RUNTIME = re.compile(
    r"^/(?:workbench|api/v[12]|health|goal-assets|brief-assets|login)(?:/|$)"
)
INLINE = re.compile(
    r"(?<!\\)\]\([ \t]*(?:<([^>\n]+)>|((?:[^\s()]|\([^()\n]*\))+))"
    r"""(?:\s+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*\)"""
)
DEFINITION = re.compile(r"^ {0,3}\[[^\]\n]+\]:\s*(?:<([^>]+)>|(\S+))")


class Document(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.anchors = set()
        self.links = []
        text = path.read_text(encoding="utf-8-sig")
        if path.suffix.lower() == ".md":
            text = self.markdown(text)
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value and key in {"href", "src"}:
                self.links.append((self.getpos()[0], value))
            # The workflow guide routes its hash to sections using data-road.
            if value and (
                key == "id"
                or (tag == "a" and key == "name")
                or (tag == "section" and key == "data-road")
            ):
                self.anchors.add(value)

    def markdown(self, text):
        # Preserve line numbers even in comments, fences and indented examples.
        lines = []
        fence = ""
        for line in text.splitlines():
            if fence:
                if re.fullmatch(r" {0,3}" + fence + fence[0] + r"*\s*", line):
                    fence = ""
                lines.append("")
            elif opening := re.match(r"^ {0,3}(`{3,}|~{3,})", line):
                fence = opening[1]
                lines.append("")
            else:
                lines.append("" if line.startswith(("    ", "\t")) else line)
        clean = re.sub(
            r"<!--.*?-->",
            lambda m: "\n" * m[0].count("\n"),
            "\n".join(lines),
            flags=re.DOTALL,
        )
        output = []
        for number, line in enumerate(clean.split("\n"), 1):
            if heading := re.match(r"^ {0,3}#{1,6}\s+(.+)", line):
                title = (
                    re.sub(r"<[^>]*>|\]\([^)]*\)", "", unescape(heading[1]))
                    .strip()
                    .lower()
                )
                slug = re.sub(r"[^\w -]", "", title).replace(" ", "-")
                anchor = slug
                n = 0
                while anchor in self.anchors:
                    n += 1
                    anchor = f"{slug}-{n}"
                self.anchors.add(anchor)
            line = re.sub(r"(`+).*?\1", "", line)
            for pattern in (INLINE, DEFINITION):
                for match in pattern.finditer(line):
                    self.links.append((number, unescape(match[1] or match[2])))
            output.append(line)
        return "\n".join(output)


def documents(root):
    yield from root.glob("*.md")
    # These are documentation roots. Frontend index files and financial
    # fixtures have their own browser/ingestion tests and URL semantics.
    for name in (
        "docs",
        ".github",
        "skills",
        "examples",
        "evaluation",
        "deploy",
        "tests/fixtures",
        "frontend",
        "dev",
    ):
        for path in (root / name).rglob("*"):
            if "node_modules" in path.parts or not path.is_file():
                continue
            if path.suffix.lower() == ".md" or (
                name == "docs" and path.suffix.lower() in DOCS
            ):
                yield path


def check(root):
    root = root.resolve(strict=True)
    index = {}
    stats = Counter()
    failures = []

    def read(path):
        if path not in index:
            index[path] = Document(path)
        return index[path]

    def validate(source, raw):
        value = raw.strip()
        if not value or value == "#" or value.startswith(("${", "{{", "<%")):
            stats["placeholders"] += 1
            return
        if value.startswith("//") and not value.startswith("///"):
            stats["external"] += 1
            return
        url = urlsplit(value)
        if url.scheme in ("http", "https", "mailto", "tel", "data"):
            stats["external"] += 1
            return
        name = unquote(url.path, errors="strict").replace("\\", "/")
        fragment = unquote(url.fragment, errors="strict")
        if not url.scheme and RUNTIME.match(name) and ".." not in name.split("/"):
            stats["runtime"] += 1
            return
        if url.scheme or name.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", name):
            return "absolute or unsupported destination"
        stats["local"] += 1
        dest = (source.parent / name if name else source).resolve()
        if not dest.is_relative_to(root):
            return "outside repository"
        if not dest.exists():
            return "missing path"
        if fragment and dest.is_file() and dest.suffix.lower() in DOCS:
            if dest.name == "CAGENTOS_2_RESEARCH_VIEWS.html" and re.fullmatch(
                r"(?:industry|company|event)/[\w./-]+", fragment
            ):
                stats["runtime"] += 1
                return
            stats["anchors"] += 1
            if fragment not in read(dest).anchors:
                return "missing anchor"
        return None

    for source in sorted(documents(root)):
        stats["files"] += 1
        where = source.relative_to(root)
        try:
            if not source.resolve().is_relative_to(root):
                raise ValueError("source outside repository")
            doc = read(source)
        except (OSError, ValueError, RuntimeError) as exc:
            failures.append(f"{where} {exc}")
            continue
        for number, raw in sorted(doc.links):
            try:
                error = validate(source, raw)
            except (OSError, ValueError, RuntimeError) as exc:
                error = str(exc)
            if error:
                failures.append(f"{where}:{number} {error} -> {raw}")
    if not stats["files"]:
        failures.append("no documentation found")
    return stats, failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    if not args.root.is_dir():
        parser.error("expected repository directory")
    stats, failures = check(args.root)
    for failure in failures:
        print(f"FAIL {failure}")
    print(
        "docs",
        *(
            f"{k}={stats[k]}"
            for k in (
                "files",
                "local",
                "anchors",
                "runtime",
                "placeholders",
                "external",
            )
        ),
        f"errors={len(failures)}",
    )
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
