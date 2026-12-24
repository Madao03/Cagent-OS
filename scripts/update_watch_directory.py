"""Build public lookup snapshots only. No prices, accounts or orders."""

import argparse
import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

_REQUIRED = ("cik", "name", "ticker", "exchange")
_TICKER = re.compile(r"[A-Z][A-Z0-9.-]{0,11}")
_ASSET = re.compile(r"[A-Z0-9]{1,32}")
_VENUES = {"NASDAQ", "NYSE"}
_QUOTES = {"USDT", "USDC"}
_SEC = "SEC company_tickers_exchange.json"
_BINANCE = "Binance exchangeInfo"
_PAIR_URL = "https://data-api.binance.vision/api/v3/exchangeInfo"
_OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "src/cagent_os/interfaces/http/static/workbench"
)


def _check(valid, reason):
    if not valid:
        raise ValueError(reason)


def _time(value):
    _check(isinstance(value, str) and "T" in value, "缺少目录取得时点")
    stamp = datetime.fromisoformat(value)
    _check(stamp.utcoffset() is not None, "时点缺少时区")
    return stamp.astimezone(UTC)


def _issuer(symbol, title, cik):
    venue, _, ticker = symbol.partition(":")
    _check(venue in _VENUES and _TICKER.fullmatch(ticker), "invalid ticker")
    _check(type(cik) is int and 0 < cik < 10**10, "invalid cik")
    # JavaScript measures string length in UTF-16 code units.
    _check(
        isinstance(title, str)
        and title.strip()
        and len(title.encode("utf-16-le")) <= 400,
        "invalid name",
    )
    return venue


def normalize_index(payload):
    _check(isinstance(payload, dict), "malformed payload")
    fields, data = payload.get("fields"), payload.get("data")
    _check(isinstance(fields, list) and isinstance(data, list), "malformed payload")
    pos = {}
    for i, field in enumerate(fields):
        _check(isinstance(field, str) and field not in pos, "malformed fields")
        pos[field] = i
    _check(all(field in pos for field in _REQUIRED), "missing required field")
    result = {}
    for row in data:
        _check(isinstance(row, list) and len(row) == len(fields), "malformed row")
        venue = row[pos["exchange"]]
        if venue is None:
            continue
        _check(isinstance(venue, str), "malformed exchange")
        venue = venue.upper()
        if venue not in _VENUES:
            continue
        ticker, cik, name = row[pos["ticker"]], row[pos["cik"]], row[pos["name"]]
        _check(isinstance(ticker, str), "invalid ticker")
        title = " ".join(name.split()) if isinstance(name, str) else ""
        symbol = f"{venue}:{ticker}"
        _issuer(symbol, title, cik)
        entry = [symbol, title, cik]
        if symbol in result and result[symbol] != entry:
            raise ValueError("conflicting duplicate symbol")
        result[symbol] = entry
    _check(result, "empty index")
    return [result[s] for s in sorted(result)]


def _spot(symbol, base, quote):
    return (
        isinstance(base, str)
        and _ASSET.fullmatch(base)
        and isinstance(quote, str)
        and quote in _QUOTES
        and base != quote
        and symbol == f"BINANCE:{base}{quote}"
    )


def normalize_pairs(payload):
    _check(
        isinstance(payload, dict) and isinstance(payload.get("symbols"), list),
        "malformed exchangeInfo",
    )
    pairs = {}
    for item in payload["symbols"]:
        if not isinstance(item, dict) or item.get("status") != "TRADING":
            continue
        if item.get("isSpotTradingAllowed") is not True:
            continue
        base, quote = item.get("baseAsset"), item.get("quoteAsset")
        symbol = item.get("symbol")
        if not isinstance(symbol, str):
            continue
        key = f"BINANCE:{symbol}"
        if _spot(key, base, quote):
            pairs[key] = [key, base, quote]
    _check(pairs, "empty spot index")
    return [pairs[s] for s in sorted(pairs)]


def _coverage(item):
    _check(
        isinstance(item, dict)
        and type(item.get("schema")) is int
        and item["schema"] == 1,
        "invalid schema",
    )
    _check(item.get("source") in (_SEC, _BINANCE), "invalid source")
    _check(
        isinstance(item.get("sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", item["sha256"]),
        "invalid source digest",
    )
    _time(item.get("retrieved"))
    rows = item.get("rows")
    _check(isinstance(rows, list) and 0 < len(rows) <= 50000, "invalid row count")
    counts = Counter()
    previous = ""
    for row in rows:
        _check(
            isinstance(row, list)
            and len(row) == 3
            and isinstance(row[0], str)
            and previous < row[0],
            "invalid or repeated row",
        )
        previous = row[0]
        if item["source"] == _SEC:
            counts[_issuer(*row)] += 1
        else:
            _check(_spot(*row), "invalid spot pair")
            counts[row[2]] += 1
    # Reject a well-formed partial file even on first installation.
    keys, minimum = (_VENUES, 1000) if item["source"] == _SEC else (_QUOTES, 100)
    _check(all(counts[k] >= minimum for k in keys), "目录疑似不完整，保留旧版")
    return counts


def _snapshot(raw, retrieved, source, normalize):
    item = {
        "schema": 1,
        "source": source,
        "retrieved": _time(retrieved).isoformat(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "rows": normalize(json.loads(raw)),
    }
    _coverage(item)
    return item


def snapshot(raw, retrieved):
    return _snapshot(raw, retrieved, _SEC, normalize_index)


def pair_snapshot(raw, retrieved):
    return _snapshot(raw, retrieved, _BINANCE, normalize_pairs)


def publish(data, path):
    counts = _coverage(data)
    if path.exists():
        old = json.loads(path.read_bytes())
        if (
            isinstance(old, dict)
            and old.get("demo") is True
            and old.get("source") == "demo"
        ):
            return _replace(data, path)
        prior = _coverage(old)
        _check(old["source"] == data["source"], "不能跨来源替换")
        _check(
            all(counts[k] * 10 >= n * 9 for k, n in prior.items()),
            "分组缩减超过 10%，请复核",
        )
        _check(
            _time(data["retrieved"]) >= _time(old["retrieved"]), "拒绝覆盖较新的目录"
        )
        if data["sha256"] == old["sha256"] and data["rows"] == old["rows"]:
            return False
    return _replace(data, path)


def _replace(data, path):
    buf = (
        json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        + "\n"
    )
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            tmp = Path(file.name)
            file.write(buf)
            file.flush()
            os.fsync(file.fileno())
        tmp.chmod(0o644)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return True


_SPOT_RE = re.compile(r"([A-Z0-9]{1,32})-(USDT|USDC)", re.ASCII)
_SWAP_RE = re.compile(r"([A-Z0-9]{1,32})-(USDT|USDC)-SWAP", re.ASCII)


def okx_products(payload, family):
    if family not in ("SPOT", "SWAP"):
        raise ValueError("family must be 'SPOT' or 'SWAP'")
    _check(isinstance(payload, dict), "payload must be a JSON object")
    if payload.get("code") != "0":
        raise ValueError("payload code must be the string '0'")

    data = payload.get("data")
    if not isinstance(data, list) or not data:
        raise ValueError("payload data must be a nonempty list")

    pattern = _SPOT_RE if family == "SPOT" else _SWAP_RE
    rows = set()

    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("instType") != family or item.get("state") != "live":
            continue

        # Restrict to ordinary crypto listings. Single-stock derivatives may
        # otherwise be mistaken for the equity with the same short code.
        if item.get("instCategory") != "1" or item.get("ruleType") != "normal":
            continue
        inst_id = item.get("instId")
        if not isinstance(inst_id, str):
            continue

        match = pattern.fullmatch(inst_id)
        if match is None:
            continue
        base, quote = match.groups()

        if family == "SPOT":
            if item.get("baseCcy") != base or item.get("quoteCcy") != quote:
                continue
            chart_id = f"OKX:{base}{quote}"
        else:
            if (
                item.get("ctType") != "linear"
                or item.get("settleCcy") != quote
                or item.get("uly") != f"{base}-{quote}"
            ):
                continue
            chart_id = f"OKX:{base}{quote}.P"

        rows.add(("OKX:" + inst_id, base, quote, family, chart_id))

    if not rows:
        raise ValueError("no valid OKX instruments found")

    return [list(row) for row in sorted(rows)]


# Keep public providers fixed. There is no symbol query, member ID or private
# account configuration on this path. Refreshes run outside the web service.
_EQUITIES = {"CT": ("TSX", "CAD"), "PW": ("GPW", "PLN"), "IM": ("MIL", "EUR")}
_PRODUCT_MIN = {
    "okxspot": 150,
    "okxswap": 100,
    "binperp": 200,
    "currency": 100,
    "CT": 100,
    "PW": 100,
    "IM": 100,
}
_FIGI_URL = "https://api.openfigi.com/v3/filter"


def product_urls():
    return {
        "okxspot": "https://www.okx.com/api/v5/public/instruments?instType=SPOT",
        "okxswap": "https://www.okx.com/api/v5/public/instruments?instType=SWAP",
        "binperp": "https://fapi.binance.com/fapi/v1/exchangeInfo",
        "currency": "https://api.exchange.coinbase.com/products",
        **dict.fromkeys(_EQUITIES, _FIGI_URL),
    }


def _other_pairs(source, payload):
    futures = source == "binperp"
    listing = (
        payload.get("symbols") if futures and isinstance(payload, dict) else payload
    )
    _check(isinstance(listing, list), "malformed products")
    rows = set()
    for item in listing:
        if not isinstance(item, dict):
            continue
        if futures:
            base, unit = item.get("baseAsset"), item.get("quoteAsset")
            if not (
                _spot("BINANCE:" + str(item.get("symbol")), base, unit)
                and item.get("contractType") == "PERPETUAL"
                and item.get("underlyingType") == "COIN"
                and item.get("status") == "TRADING"
                and item.get("marginAsset") == unit
                and item.get("pair") == item["symbol"]
            ):
                continue
            symbol = f"BINANCE:{base}{unit}.P"
            family = "SWAP"
        else:
            base, unit = item.get("base_currency"), item.get("quote_currency")
            if not (
                isinstance(base, str)
                and _ASSET.fullmatch(base)
                and unit == "USD"
                and item.get("id") == f"{base}-{unit}"
                and item.get("status") == "online"
                and item.get("trading_disabled") is False
                and item.get("cancel_only") is False
            ):
                continue
            symbol = f"COINBASE:{base}{unit}"
            family = "SPOT"
        rows.add((symbol, base, unit, family, symbol))
    return [list(row) for row in sorted(rows)]


def _equities(source, payload):
    venue, unit = _EQUITIES[source]
    _check(
        isinstance(payload, dict)
        and isinstance(payload.get("data"), list)
        and not payload.get("next")
        and payload.get("total") == len(payload["data"]),
        "incomplete page",
    )
    names = {}
    for row in payload["data"]:
        _check(isinstance(row, dict), "invalid listing")
        if (
            row.get("exchCode") != source
            or row.get("marketSector") != "Equity"
            or row.get("securityType") != "Common Stock"
        ):
            continue
        _check(
            all(
                isinstance(row.get(field), str) and row[field]
                for field in ("ticker", "name", "figi")
            ),
            "invalid issuer",
        )
        code = row["ticker"]
        title = " ".join(row["name"].split())
        if (
            not re.fullmatch(r"[A-Z][A-Z0-9]{0,11}", code)
            or not title
            or len(title) > 150
        ):
            continue
        key = venue + ":" + code
        names.setdefault(key, {})[row["figi"]] = [key, code, unit, "STOCK", key, title]
    # Do not collapse two instruments to one ticker on the same exchange.
    return [
        next(iter(names[key].values())) for key in sorted(names) if len(names[key]) == 1
    ]


def _fetch_equities(source, post):
    query = {
        "exchCode": source,
        "currency": _EQUITIES[source][1],
        "marketSecDes": "Equity",
        "securityType": "Common Stock",
    }
    rows = []
    seen = set()
    total = None
    for _ in range(100):
        page = post(query)
        _check(
            isinstance(page, dict)
            and type(page.get("total")) is int
            and isinstance(page.get("data"), list),
            "bad page",
        )
        if total is None:
            total = page["total"]
        _check(
            total == page["total"] and isinstance(page["data"], list) and page["data"],
            "bad page",
        )
        rows.extend(page["data"])
        cursor = page.get("next")
        if not cursor:
            _check(len(rows) == total, "truncated directory")
            return json.dumps(
                {"data": rows, "total": total},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        _check(isinstance(cursor, str) and cursor not in seen, "repeated cursor")
        seen.add(cursor)
        query = {**query, "start": cursor}
    raise ValueError("too many pages")


def products(source, raw, retrieved):
    _check(source in _PRODUCT_MIN, "unsupported product source")
    payload = json.loads(raw)
    if source in _EQUITIES:
        rows = _equities(source, payload)
    elif source in ("okxspot", "okxswap"):
        rows = okx_products(payload, "SPOT" if source == "okxspot" else "SWAP")
    else:
        rows = _other_pairs(source, payload)
    _check(_PRODUCT_MIN[source] <= len(rows) <= 10000, "目录疑似不完整，保留旧版")
    return {
        "source": source,
        "retrieved": _time(retrieved).isoformat(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "rows": rows,
    }


def update_products(path, fetch):
    previous = (
        json.loads(path.read_bytes()) if path.exists() else {"schema": 1, "sources": {}}
    )
    _check(previous.get("schema") == 1, "invalid product schema")
    sources = dict(previous["sources"])
    issues = []
    for name, url in product_urls().items():
        try:
            raw, stamp = fetch(name, url)
            item = products(name, raw, stamp)
            if name in sources:
                old = sources[name]
                _check(
                    old["source"] == name
                    and _time(old["retrieved"]) <= _time(item["retrieved"]),
                    "旧版本或来源不符",
                )
                _check(
                    len(item["rows"]) * 10 >= len(old["rows"]) * 9, "市场缩减超过 10%"
                )
                if item["rows"] == old["rows"] and item["sha256"] == old["sha256"]:
                    continue
            sources[name] = item
        except (
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            OSError,
            RuntimeError,
        ) as exc:
            issues.append((name, type(exc).__name__))
    updated = {"schema": 1, "sources": sources}
    if sources and previous != updated:
        _replace(updated, path)
    return issues


def _product_fetcher():
    import time

    import httpx

    next_page = 0.0

    def read(url, query=None):
        nonlocal next_page
        if query is not None:
            # Leave headroom below the anonymous five-page/minute filter limit.
            time.sleep(max(0, next_page - time.monotonic()))
            next_page = time.monotonic() + 13
        buf = bytearray()
        try:
            with httpx.stream(
                "POST" if query else "GET",
                url,
                json=query,
                trust_env=False,
                follow_redirects=False,
                timeout=30,
            ) as response:
                _check(response.status_code == 200, "数据源暂不可用")
                for chunk in response.iter_bytes(chunk_size=65536):
                    _check(
                        len(buf) + len(chunk) <= 8 * 1024 * 1024, "response too large"
                    )
                    buf.extend(chunk)
        except httpx.HTTPError as exc:
            raise RuntimeError("public reference unavailable") from exc
        return bytes(buf)

    def fetch(name, url):
        if name in _EQUITIES:
            raw = _fetch_equities(name, lambda query: json.loads(read(url, query)))
        else:
            raw = read(url)
        return raw, datetime.now(UTC).isoformat(timespec="seconds")

    return fetch


def _fetch_binance():
    import httpx

    raw = bytearray()
    with httpx.stream(
        "GET",
        _PAIR_URL,
        headers={"Accept-Encoding": "identity"},
        trust_env=False,
        follow_redirects=False,
        timeout=25,
    ) as response:
        _check(response.status_code == 200, "Binance 公共目录下载失败")
        for chunk in response.iter_bytes(chunk_size=65536):
            _check(
                len(raw) + len(chunk) <= 32 * 1024 * 1024, "Binance 目录超出大小限制"
            )
            raw.extend(chunk)
    return bytes(raw)


def main():
    parser = argparse.ArgumentParser(
        description="更新自选参考目录，不连接账户或订阅行情"
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--fetch-sec", action="store_true", help="仅拉取 SEC 官方公开代码表"
    )
    source.add_argument(
        "--fetch-binance", action="store_true", help="仅更新 Binance 公开现货交易对"
    )
    source.add_argument(
        "--fetch-products",
        action="store_true",
        help="更新公开交易工具，同步 OKX、Binance 合约、Coinbase 和 OpenFIGI",
    )
    source.add_argument(
        "--refresh-all", action="store_true", help="逐来源刷新全部公开目录"
    )
    args = parser.parse_args()
    if args.fetch_products or args.refresh_all:
        issues = []
        if args.refresh_all:
            import httpx

            from cagent_os.research.public_feed import FeedError

            for key in ("sec", "binance"):
                try:
                    _simple_update(key == "sec")
                except (
                    FeedError,
                    httpx.HTTPError,
                    ValueError,
                    TypeError,
                    OSError,
                ) as exc:
                    issues.append((key, type(exc).__name__))
        issues.extend(
            update_products(_OUTPUT / "product-index.json", _product_fetcher())
        )
        if issues:
            raise SystemExit("以下目录更新失败，保留原有版本 " + str(issues))
        print("公开交易工具更新完成")
    else:
        _simple_update(args.fetch_sec)


def _simple_update(sec):
    if sec:
        from cagent_os.research.public_feed import _INDEX, _Session

        raw = _Session().get(_INDEX)
        output = _OUTPUT / "issuer-index.json"
        build = snapshot
    else:
        raw = _fetch_binance()
        output = _OUTPUT / "pair-index.json"
        build = pair_snapshot
    item = build(raw, datetime.now(UTC).isoformat(timespec="seconds"))
    changed = publish(item, output)
    print(
        "已更新" if changed else "无变更",
        len(item["rows"]),
        "条参考记录",
        item["source"],
    )


if __name__ == "__main__":
    main()
