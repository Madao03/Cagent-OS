"""Bounded, public-only SEC reader for the isolated daily worker.

Reads 8-K/8-K/A item 2.02 exhibit 99.1 only. The parent persists the returned
cursor *with* the event. Publication here is the SEC acceptance timestamp, not
an estimate of when the company may first have made its announcement elsewhere.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import httpx
from bs4 import BeautifulSoup, NavigableString

from cagent_os.data_layer.adapters.edgar_adapter import _USER_AGENT

SOURCE = "SEC EDGAR"
_INDEX = "https://www.sec.gov/files/company_tickers_exchange.json"
_MAX_BYTES = 5 * 1024 * 1024
_SYMBOL = re.compile(r"(NASDAQ|NYSE|AMEX):([A-Z][A-Z0-9.-]{0,11})")
_ACC = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_DOC = re.compile(
    r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,180}(?:\.[a-zA-Z0-9_-]+)*\.html?", re.IGNORECASE | re.ASCII
)
_INVISIBLE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.IGNORECASE)


class FeedError(Exception):
    """A source gap. Do not advance the previous cursor."""


def _now() -> datetime:
    return datetime.now(UTC)


class _Session:
    """No cookies, proxy credentials, redirects, client-selected URLs or input paths."""

    def __init__(self):
        self.next_read = 0.0
        self.deadline = time.monotonic() + 40.0

    def get(self, url: str) -> bytes:
        if not url.startswith(("https://www.sec.gov/", "https://data.sec.gov/")):
            raise FeedError("仅允许 SEC 官方来源")
        time.sleep(max(0.0, self.next_read - time.monotonic()))
        self.next_read = time.monotonic() + 0.35
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise FeedError("SEC 检查超时")
        try:
            with httpx.stream(
                "GET",
                url,
                headers={"User-Agent": _USER_AGENT, "Accept-Encoding": "identity"},
                trust_env=False,
                follow_redirects=False,
                timeout=min(left, 9.0),
            ) as response:
                if response.status_code != 200:
                    raise FeedError(f"SEC 请求未成功（HTTP {response.status_code}）")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > _MAX_BYTES:
                        raise FeedError("SEC 单份原件超过大小限制")
                    if time.monotonic() > self.deadline:
                        raise FeedError("SEC 检查超时")
                    raw.extend(chunk)
                return bytes(raw)
        except httpx.TimeoutException:
            raise FeedError("SEC 检查超时") from None
        except httpx.HTTPError:
            raise FeedError("SEC 网络请求失败") from None


def _issuer(session: _Session, symbol: str) -> tuple[str, dict]:
    match = _SYMBOL.fullmatch(symbol)
    if not match:
        raise FeedError("请输入含交易所的美股代码")
    exchange, ticker = match.groups()
    data = json.loads(session.get(_INDEX))
    if data["fields"] != ["cik", "name", "ticker", "exchange"]:
        raise FeedError("SEC 标的索引格式变化")
    codes = {
        str(cik)
        for cik, _, key, venue in data["data"]
        if key == ticker and str(venue).upper() == exchange
    }
    if len(codes) != 1 or not re.fullmatch(r"[0-9]{1,10}", cik := next(iter(codes))):
        raise FeedError("SEC 发行人与交易工具未唯一匹配")
    padded = cik.zfill(10)
    issuer = json.loads(
        session.get(f"https://data.sec.gov/submissions/CIK{padded}.json")
    )
    pairs = set(
        zip(issuer["tickers"], (ex.upper() for ex in issuer["exchanges"]), strict=True)
    )
    if (
        str(issuer["cik"]).zfill(10) != padded
        or (ticker, exchange) not in pairs
        or not isinstance(issuer.get("name"), str)
        or not issuer["name"].strip()
    ):
        raise FeedError("SEC 发行人身份不一致")
    return str(int(cik)), issuer


def _stamp(value: str, *, upper=False) -> datetime:
    if len(value) == 10:
        at = datetime.combine(date.fromisoformat(value), datetime.min.time(), UTC)
        if upper:
            at += timedelta(days=1, microseconds=-1)
        return at
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise FeedError("SEC 时间范围必须携带时区")
    return at.astimezone(UTC)


@dataclass(frozen=True, order=True)
class _Filing:
    accepted: datetime
    accession: str
    form: str
    report: str


def _recent(issuer: dict) -> tuple[list[_Filing], datetime]:
    recent = issuer["filings"]["recent"]
    columns = ("form", "accessionNumber", "reportDate", "acceptanceDateTime", "items")
    filings = []
    oldest = None
    for form, accession, report, timestamp, items in zip(
        *(recent[f] for f in columns), strict=True
    ):
        if not isinstance(timestamp, str) or "T" not in timestamp:
            raise FeedError("SEC 记录缺少受理时间")
        accepted = _stamp(timestamp)
        oldest = min(oldest, accepted) if oldest else accepted
        if form not in ("8-K", "8-K/A") or "2.02" not in [
            v.strip() for v in items.split(",")
        ]:
            continue
        if not _ACC.fullmatch(accession) or not report:
            raise FeedError("SEC 记录缺少有效档案号或事件日期")
        filings.append(
            _Filing(accepted, accession, form, date.fromisoformat(report).isoformat())
        )
    if not oldest or not filings:
        raise FeedError("近期索引缺少可核对的 8-K 业绩披露")
    return sorted(filings), oldest


def _exhibit(session: _Session, cik: str, filing: _Filing) -> tuple[str, bytes]:
    folder = f"/Archives/edgar/data/{cik}/{filing.accession.replace('-', '')}/"
    index = session.get(f"https://www.sec.gov{folder}{filing.accession}-index.htm")
    page = BeautifulSoup(index, "lxml")
    links = set()
    for tr in page.find_all("tr"):
        cells = tr.find_all("td")
        if len(cells) < 4 or cells[3].get_text(strip=True).upper() not in {
            "EX-99.1",
            "EX-99.01",
        }:
            continue
        target = cells[2].find("a", href=True)
        if target is None:
            raise FeedError("SEC 附件缺少链接")
        href = target["href"]
        # Never follow a link as-is. Require the current CIK and exact accession.
        if not href.startswith(folder) or not _DOC.fullmatch(href[len(folder) :]):
            raise FeedError("SEC 附件超出本次披露目录")
        links.add("https://www.sec.gov" + href)
    if len(links) != 1:
        raise FeedError("未能唯一定位 SEC 业绩附件 99.1")
    url = links.pop()
    raw = session.get(url)
    envelope = re.search(rb"<FILENAME>\s*([^<\s]+)", raw[:1024], re.IGNORECASE)
    if envelope and envelope[1] != url.rsplit("/", 1)[1].encode("ascii"):
        raise FeedError("SEC 附件名称与档案索引不符")
    return url, raw


def _plaintext(raw: bytes) -> str:
    # EDGAR sometimes wraps HTML in SGML. Keep visible rows together, not a
    # stream of independent cells; introduce line breaks at block boundaries.
    doc = BeautifulSoup(raw, "lxml")
    for tag in doc.select(
        'script,style,noscript,head,iframe,svg,[hidden],[aria-hidden="true"]'
    ):
        tag.decompose()
    for tag in doc.find_all(style=_INVISIBLE):
        tag.decompose()
    for row in doc.find_all("tr"):
        if not row.find("tr"):
            cells = [td.get_text(" ", strip=True) for td in row.find_all(["td", "th"])]
            row.replace_with(
                NavigableString("\n" + " | ".join(filter(None, cells)) + "\n")
            )
    for tag in doc.find_all(
        ["div", "p", "li", "br", "h1", "h2", "h3", "h4", "text", "table"]
    ):
        tag.insert_before("\n")
        tag.insert_after("\n")
    text = "\n".join(
        t for line in doc.get_text().splitlines() if (t := " ".join(line.split()))
    )
    if len(text) < 200 or not re.search(
        r"\b(?:revenue|sales|earnings|net (?:income|loss))\b", text, re.IGNORECASE
    ):
        raise FeedError("SEC 业绩附件正文不足或内容异常")
    if len(text) > 180_000:
        raise FeedError("SEC 业绩附件文本过长")
    return text


def _event(
    session: _Session, symbol: str, cik: str, issuer: dict, filing: _Filing
) -> dict:
    url, raw = _exhibit(session, cik, filing)
    received = _now()
    text = _plaintext(raw)
    return {
        "source": SOURCE,
        "symbol": symbol,
        "url": url,
        "event_id": f"sec:{cik}:8-K:2.02:{filing.report}:99.1",
        "title": f"{issuer['name']} · {filing.form} 业绩公告 · {filing.report}",
        "text": text,
        "locator": f"SEC {filing.accession} · Item 2.02 · EX-99.1",
        "occurred_at": filing.report,
        "published_at": filing.accepted.isoformat(),
        "received_at": received.isoformat(),
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
    }


def collect(
    symbol: str,
    cursor: str | None = None,
    *,
    since: str | None = None,
    until: str | None = None,
) -> dict:
    """Read one original per page. Start at latest, or backfill a UTC range.

    A date-only end includes that entire UTC date. Scope is the SEC recent
    submissions index. A stored accession set handles later additions with
    tied or out-of-order acceptance times. The caller persists on success only.
    """
    try:
        start = _stamp(since) if since is not None else None
        end = _stamp(until, upper=True) if until is not None else None
        if start and end and start > end:
            raise FeedError("SEC 时间范围倒置")
        session = _Session()
        cik, issuer = _issuer(session, symbol)
        filings, oldest = _recent(issuer)
        now = _now()
        ceiling = min(end, now) if end else now
        if start and start > now:
            raise FeedError("SEC 起始时间晚于当前时间")
        if cursor is not None:
            state = json.loads(cursor)
            if [symbol, cik, since, until] != state["scope"] or state["v"] != 1:
                raise FeedError("SEC 游标与当前标的、时间范围不匹配")
            floor = _stamp(state["floor"])
            seen = set(state["seen"])
            if not all(_ACC.fullmatch(v) for v in seen):
                raise FeedError("SEC 游标格式异常")
        else:
            candidates = [f for f in filings if f.accepted <= ceiling]
            if not start and not candidates:
                raise FeedError("SEC 近期索引未覆盖指定起点")
            floor = start if start else candidates[-1].accepted
            seen = set()
        if issuer["filings"].get("files") and floor < oldest:
            raise FeedError("补查起点早于 SEC 近期索引，需补历史分卷")
        qualifying = [f for f in filings if floor <= f.accepted <= ceiling]
        if not seen <= {f.accession for f in qualifying}:
            raise FeedError("SEC 近期索引不再覆盖上次记录，需核对来源")
        pending = [f for f in qualifying if f.accession not in seen]
        events = []
        if pending:
            events.append(_event(session, symbol, cik, issuer, pending[0]))
            seen.add(pending[0].accession)
        return {
            "events": events,
            "cursor": json.dumps(
                {
                    "v": 1,
                    "scope": [symbol, cik, since, until],
                    "floor": floor.isoformat(),
                    "seen": sorted(seen),
                },
                separators=(",", ":"),
            ),
            "source": SOURCE,
            "checked_at": _now().isoformat(),
            "has_more": len(pending) > 1,
        }
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
        IndexError,
    ):
        raise FeedError("SEC 索引、时间范围或游标格式异常") from None


def main() -> int:
    """One stdin request per isolated process. No user plans or keys accepted."""
    try:
        request = json.loads(sys.stdin.buffer.read(16385))
        if not isinstance(request, dict) or request.keys() - {
            "symbol",
            "cursor",
            "since",
            "until",
        }:
            raise FeedError("SEC 请求参数不受支持")
        result = collect(**request)
    except FeedError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    except (ValueError, TypeError, RecursionError):
        print(json.dumps({"error": "SEC 请求格式错误"}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
