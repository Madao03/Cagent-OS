"""Isolated reader for three fixed public Nasdaq earnings estimates."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import httpx

from cagent_os.research.g1_feed import FeedError, _get, _local_proxy

TICKERS = ("MU", "NVDA", "AMD")
_API = "https://api.nasdaq.com/api/analyst/{}/earnings-date"


def _date(text):
    for pattern in ("%b %d, %Y", "%B %d, %Y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    raise ValueError("Invalid earnings date")


def _estimate(ticker, payload):
    data = payload["data"]
    if payload["status"]["rCode"] != 200 or data["heading"].strip() != f"{ticker} Earnings Date":
        raise ValueError("Unexpected response")
    title = re.fullmatch(
        rf"Earnings announcement\*? for {ticker}:\s*(.*)", data["announcement"].strip()
    )
    if not title:
        raise ValueError("Unexpected ticker")
    day = title[1].strip()
    report = " ".join(data["reportText"].split())
    # A dated announcement can coexist with an explicit TBA in the same response.
    if re.search(r"\b(TBA|TBD|to be announced)\b", day + " " + report, re.IGNORECASE):
        return "tba"
    if (
        not day
        or day.upper() in {"N/A", "UNKNOWN"}
        or re.search(
            r"hasn.t provided|not provided|not available|unavailable|unknown", report, re.IGNORECASE
        )
    ):
        return "unknown"
    corroboration = re.search(
        r"report earnings on (\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d\d-\d\d|[a-z]+ \d{1,2}, \d{4})\b",
        report,
        re.IGNORECASE,
    )
    if not corroboration or _date(corroboration[1]) != _date(day):
        raise ValueError("Missing or contradictory date")
    return _date(day)


def _check(ticker):
    if ticker not in TICKERS:
        raise ValueError("Unsupported ticker")
    try:
        with httpx.Client(
            trust_env=False,
            proxy=_local_proxy(),
            follow_redirects=False,
            timeout=6,
            headers={"User-Agent": "CagentOS/1.0 (local public research client)"},
        ) as client:
            return _estimate(ticker, _get(client, _API.format(ticker)))
    except (
        FeedError,
        httpx.HTTPError,
        ValueError,
        AttributeError,
        KeyError,
        TypeError,
        RecursionError,
    ):
        return "error"


def collect():
    with ThreadPoolExecutor(max_workers=len(TICKERS)) as pool:
        return dict(zip(TICKERS, pool.map(_check, TICKERS), strict=True))


if __name__ == "__main__":
    print(json.dumps(collect()))
