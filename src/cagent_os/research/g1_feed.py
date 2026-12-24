"""One isolated public OHLCV request. No credentials, user URLs or user files."""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import UTC, date, datetime
from urllib.parse import urlsplit
from urllib.request import getproxies

import httpx

_ETFS = ("NYSE:SPY", "NASDAQ:QQQ", "NASDAQ:SOXX")
SYMBOLS = (
    "NASDAQ:MU",
    "NASDAQ:NVDA",
    "NASDAQ:AMD",
    *_ETFS,
    "OKX:BTC-USDT",
    "OKX:ETH-USDT",
)
_NASDAQ = "https://api.nasdaq.com/api/quote/"
_OKX = "https://openapi.okx.com/api/v5/market/history-candles"
_NUMBER = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")
_MAX_BYTES = 1024 * 1024


class FeedError(Exception):
    """Only a fixed error description may cross the process boundary."""


def _local_proxy() -> str | None:
    # On macOS the user's ordinary network may require an OS loopback relay.
    # The worker never inherits environment proxies or sends proxy credentials.
    if sys.platform == "darwin":
        proxy = urlsplit(getproxies().get("https", ""))
        if (
            proxy.scheme == "http"
            and proxy.hostname in {"127.0.0.1", "::1"}
            and not proxy.username
            and not proxy.password
            and proxy.port
        ):
            return f"http://{proxy.netloc}"
    return None


def _get(client: httpx.Client, url: str, **params) -> dict:
    client.cookies.clear()
    with client.stream("GET", url, params=params) as response:
        if response.status_code != 200:
            raise FeedError(f"行情源返回 HTTP {response.status_code}")
        raw = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            if len(raw) + len(chunk) > _MAX_BYTES:
                raise FeedError("行情响应过大")
            raw.extend(chunk)
    return json.loads(raw)


def _num(value: str) -> float:
    value = value.removeprefix("$")
    if len(value) > 40 or not _NUMBER.fullmatch(value):
        raise FeedError("行情数值格式异常")
    return float(value.replace(",", ""))


def _nasdaq(client: httpx.Client, symbol: str, start: date) -> list:
    ticker = symbol.split(":")[1]
    payload = _get(
        client,
        _NASDAQ + ticker + "/historical",
        assetclass="etf" if symbol in _ETFS else "stocks",
        fromdate=start.isoformat(),
        limit=3000,
    )
    data = payload["data"]
    if payload["status"]["rCode"] != 200 or data["symbol"] != ticker:
        raise FeedError("Nasdaq 未能核实交易工具或历史行情")
    rows = data["tradesTable"]["rows"]
    if not rows or len(rows) != data["totalRecords"] or len(rows) > 3000:
        raise FeedError("Nasdaq 历史记录为空或未完整返回")
    result = []
    for row in rows:
        day = datetime.strptime(row["date"], "%m/%d/%Y").date()
        # Nasdaq sometimes sends a flat placeholder with volume N/A. Leave
        # a calendar hole instead of inventing a zero or accepting its price.
        if row["volume"] != "N/A":
            values = [_num(row[key]) for key in ("open", "high", "low", "close", "volume")]
            result.append([day.isoformat(), *values])
    return result[::-1]


def _okx(client: httpx.Client, symbol: str, start: date) -> list:
    params = {"instId": symbol.split(":")[1], "bar": "1Dutc", "limit": "300"}
    result = []
    # 12 pages cover the nine-year warmup, with no user-controlled pagination.
    for page in range(12):
        if page:
            time.sleep(0.2)
        payload = _get(client, _OKX, **params)
        if payload["code"] != "0" or len(payload["data"]) > 300:
            raise FeedError("OKX 未能返回已确认的日线")
        rows = payload["data"]
        for row in rows:
            stamp, opening, high, low, close, volume, _, _, confirm = row
            if not re.fullmatch("[0-9]{13}", stamp) or int(stamp) % 86400000:
                raise FeedError("OKX 日线未按 UTC 零点对齐")
            day = datetime.fromtimestamp(int(stamp) // 1000, UTC).date()
            if day < start:
                return result[::-1]
            if confirm == "1":
                values = [_num(v) for v in (opening, high, low, close, volume)]
                result.append([day.isoformat(), *values])
            elif confirm != "0":
                raise FeedError("OKX 日线缺少收盘状态")
        if len(rows) < 300:
            break
        params["after"] = rows[-1][0]
    return result[::-1]


def collect(symbol: str, start: date) -> list:
    if symbol not in SYMBOLS or not isinstance(start, date):
        raise FeedError("行情请求超出范围")
    with httpx.Client(
        trust_env=False,
        proxy=_local_proxy(),
        follow_redirects=False,
        timeout=8,
        headers={"User-Agent": "CagentOS/1.0 (local public research client)"},
    ) as client:
        return (_okx if symbol.startswith("OKX:") else _nasdaq)(client, symbol, start)


def main() -> int:
    try:
        symbol, since = sys.argv[1:]
        result = collect(symbol, date.fromisoformat(since))
        print(json.dumps({"rows": result}, allow_nan=False))
        return 0
    except FeedError as exc:
        reason = str(exc)
    except httpx.TimeoutException:
        reason = "行情请求超时"
    except httpx.HTTPError:
        reason = "行情网络请求失败"
    except (
        KeyError,
        IndexError,
        TypeError,
        ValueError,
        OverflowError,
        AttributeError,
        RecursionError,
    ):
        reason = "行情响应格式异常"
    print(json.dumps({"error": reason}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
