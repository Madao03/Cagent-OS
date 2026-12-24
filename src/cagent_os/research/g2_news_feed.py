"""Two fixed, unauthenticated RSS feeds. Never follow a link from a feed."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx
from lxml import etree

# Official directories: https://nvidianews.nvidia.com/rss and
# https://www.federalreserve.gov/feeds/feeds.htm
FEEDS = {
    "nvidia": (
        "NVIDIA Newsroom",
        "https://nvidianews.nvidia.com/cats/press_release.xml",
        "ir",
        ["NASDAQ:NVDA"],
    ),
    "fed": (
        "Federal Reserve",
        "https://www.federalreserve.gov/feeds/press_monetary.xml",
        "macro",
        [],
    ),
}
MAX_BYTES = 2 * 1024 * 1024


def _timestamp(raw: str) -> str:
    try:
        at = datetime.fromisoformat(raw)
    except ValueError:
        at = parsedate_to_datetime(raw)
    if at.utcoffset() is None:
        raise ValueError("缺少来源时区")
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def parse(key: str, raw: bytes) -> list[dict]:
    source, url, kind, instruments = FEEDS[key]
    if len(raw) > MAX_BYTES:
        raise ValueError("RSS 响应过大")
    parser = etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False)
    root = etree.fromstring(raw, parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("不允许自定义 XML 实体")
    entries = root.findall("{*}channel/{*}item") + root.findall("{*}entry")
    if not 1 <= len(entries) <= 200:
        raise ValueError("RSS 窗口为空或格式异常")
    results = {}
    for entry in entries:
        title = (entry.findtext("{*}title") or "").strip()
        link = entry.find("{*}link")
        if link is None:
            raise ValueError("缺少原件定位")
        locator = (link.get("href") or link.text or "").strip()
        parts = urlsplit(locator)
        if (
            not title
            or len(title) > 500
            or len(locator) > 1200
            or parts.scheme != "https"
            or parts.netloc != urlsplit(url).netloc
            or not parts.path.startswith("/")
            or "\\" in locator
            or any(c.isspace() for c in locator)
        ):
            raise ValueError("RSS 标题或官方链接无效")
        published = (
            entry.findtext("{*}pubDate")
            or entry.findtext("{*}published")
            or entry.findtext("{*}updated")
            or entry.findtext("{*}date")
            or ""
        )
        text = entry.findtext("{*}description") or entry.findtext("{*}summary") or title
        item = {
            "title": title,
            "text": text,
            "locator": locator,
            "url": locator,
            "source": source,
            "kind": kind,
            "instruments": instruments,
            "published_at": _timestamp(published.strip()),
        }
        if len(text) > 100_000 or results.setdefault(locator, item) != item:
            raise ValueError("RSS 正文过长或同一地址存在冲突")
    return list(results.values())


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in FEEDS:
        return 1
    try:
        with httpx.stream(
            "GET",
            FEEDS[sys.argv[1]][1],
            headers={"Accept-Encoding": "identity"},
            trust_env=False,
            follow_redirects=False,
            timeout=7,
        ) as response:
            if response.status_code != 200:
                return 1
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    return 1
        sys.stdout.buffer.write(body)
        return 0
    except (httpx.HTTPError, OSError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
