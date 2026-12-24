"""Local simulated inventory and per-currency marks on the existing portfolio log.

Imports are explicit upserts. Omission is never a sale. Only a zero closes a lot.
No broker client, credentials, file access, FX conversion or trade execution here.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, ValidationError

from .contracts import fingerprint
from .notebook import Operation
from .portfolio import Portfolio, Position, _event, _snapshot
from .store import Conflict, ResearchStore

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS g1_position_details (
        owner TEXT NOT NULL, version INTEGER NOT NULL,
        source TEXT NOT NULL, cost_price TEXT,
        PRIMARY KEY(owner,version),
        FOREIGN KEY(owner,version) REFERENCES portfolio_events(owner,version)
    )""",
    """CREATE TABLE IF NOT EXISTS g1_portfolio_days (
        owner TEXT NOT NULL, day TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(owner,day)
    )""",
)
_ONE = Decimal(1)
_ZERO = Decimal(0)
_AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,12})?")
_US_VENUES = {
    "MU": "NASDAQ",
    "NVDA": "NASDAQ",
    "AMD": "NASDAQ",
    "QQQ": "NASDAQ",
    "SOXX": "NASDAQ",
    "SPY": "NYSE",
}


class PortfolioUpdate(Operation):
    format: Literal["manual", "csv", "json", "okx", "usmart"]
    content: str = Field(min_length=1, max_length=262144)


def _object(pairs):
    record = {}
    for key, value in pairs:
        if key in record:
            raise ValueError("JSON 字段重复")
        if re.sub("[^a-z]", "", key.lower()) in {
            "apikey",
            "secret",
            "apisecret",
            "secretkey",
            "privatekey",
            "password",
            "passphrase",
            "authorization",
            "token",
            "accesstoken",
        }:
            raise ValueError("只接受模拟持仓，请移除凭证")
        record[key] = value
    return record


def _has_debt(value):
    return value not in (None, "") and not re.fullmatch(r"0(?:\.0+)?", str(value))


def _okx(data):
    """Simulated v5 balance data[0].details. USD average prices are not USDT."""
    if not isinstance(data, list) or len(data) != 1:
        raise ValueError("只接受单份 OKX 现货余额")
    for item in data[0]["details"]:
        ccy = item["ccy"].strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9]{1,11}", ccy):
            raise ValueError("无效的 OKX 币种")
        if any(_has_debt(item.get(key)) for key in ("liab", "crossLiab", "isoLiab")):
            raise ValueError("仅支持无负债的模拟现货")
        cash = ccy in {"USDT", "USD", "USDC"}
        # spotBal is net purchases. Transfers can make it differ from cashBal.
        row = {
            "instrument": f"CASH:{ccy}" if cash else f"OKX:{ccy}-USDT",
            "lot": "OKX",
            "label": ccy,
            "currency": ccy if cash else "USDT",
            "quantity": item["cashBal"],
        }
        # The balance envelope carries the time of the account snapshot (ms).
        stamp = data[0].get("uTime")
        if stamp not in (None, ""):
            if not re.fullmatch("[0-9]{13}", str(stamp)):
                raise ValueError("OKX 余额时点须为毫秒时间戳")
            row["as_of"] = datetime.fromtimestamp(int(stamp) / 1000, UTC)
        yield row


def _usmart(data):
    """Simulated open-assetQuery HK and US stock blocks, or one holdInfos block."""
    for block in data.get("assetSingleInfoRespVOS", [data]):
        business = str(block.get("multiAssetBusinessType", ""))
        if business not in ("", "11", "21") or _has_debt(block.get("borrowAmount")):
            raise ValueError("仅支持无负债的 uSMART 港美股普通持仓")
        if block.get("cashBalance") not in (None, ""):
            currency = {"1": "USD", "2": "HKD"}[str(block["moneyType"])]
            if business and currency != {"11": "HKD", "21": "USD"}[business]:
                raise ValueError("uSMART 现金市场与币种不一致")
            yield {
                "instrument": f"CASH:{currency}",
                "lot": "uSMART",
                "currency": currency,
                "quantity": block["cashBalance"],
            }
        for item in block["holdInfos"]:
            if item.get("businessType"):
                raise ValueError("暂不支持沽空、衍生品等特殊持仓")
            exchange = str(item.get("exchangeType", {"11": 0, "21": 5}.get(business)))
            market, money, currency = {"0": ("11", "2", "HKD"), "5": ("21", "1", "USD")}[exchange]
            if (business and business != market) or any(
                str(obj.get("moneyType", money)) != money for obj in (item, block)
            ):
                raise ValueError("uSMART 市场与币种不一致")
            symbol = item.get("code", item.get("stockCode")).strip().upper()
            if exchange == "0":
                if not re.fullmatch(r"[0-9]{1,5}", symbol):
                    raise ValueError("港股代码须为数字")
                instrument = f"HKEX:{symbol.zfill(5)}"
            else:
                if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}", symbol):
                    raise ValueError("美股代码无效")
                # The broker's US code does not identify every listing venue.
                instrument = f"{_US_VENUES.get(symbol, 'US')}:{symbol}"
            yield {
                "instrument": instrument,
                "lot": "uSMART",
                "label": item.get("name") or symbol,
                "currency": currency,
                "quantity": item["curHoldNum"],
                "cost_price": item.get("costPrice"),
            }


def _parse(command: PortfolioUpdate) -> list[dict]:
    content = command.content.removeprefix("\ufeff")
    try:
        if command.format == "csv":
            reader = csv.DictReader(io.StringIO(content, newline=""), strict=True)
            fields = reader.fieldnames or []
            if len(fields) != len(set(fields)):
                raise ValueError("CSV 表头重复")
            rows = list(reader)
            if any(None in row or None in row.values() for row in rows):
                raise ValueError("CSV 列数与表头不符")
        else:
            obj = json.loads(content, object_pairs_hook=_object, parse_float=str)
            if command.format in {"okx", "usmart"}:
                if str(obj.get("code", 0)) != "0":
                    raise ValueError("不能导入失败的模拟响应")
                if command.format == "okx":
                    rows = list(_okx(obj["data"]))
                else:
                    rows = list(_usmart(obj.get("data", obj)))
            else:
                rows = obj if isinstance(obj, list) else [obj]
    except (AttributeError, TypeError, KeyError, csv.Error, json.JSONDecodeError, RecursionError):
        raise ValueError("请核对文件格式、市场和必填字段") from None
    if not 1 <= len(rows) <= 256 or not all(isinstance(row, dict) for row in rows):
        raise ValueError("每次须提交 1 至 256 条模拟持仓")
    return rows


def _position(command, raw, now):
    row = raw.copy()
    cost = row.pop("cost_price", None)
    if cost not in (None, ""):
        if not _AMOUNT.fullmatch(str(cost)) or Decimal(str(cost)) <= 0:
            raise ValueError("成本价须为正数，未知请留空")
        cost = str(cost)
    else:
        cost = None
    row["quantity"] = str(row.get("quantity", ""))
    for key, default in (("label", row.get("instrument")), ("lot", "main"), ("as_of", now)):
        if row.get(key) in (None, ""):
            row[key] = default
    try:
        pos = Position(
            action="position",
            request_id=command.request_id,
            expected_version=command.expected_version,
            **row,
        )
    except (TypeError, ValidationError):
        raise ValueError("请核对工具、批次、数量、币种与带时区的时点") from None
    if pos.instrument.startswith("CASH:") and (
        pos.instrument != f"CASH:{pos.currency}" or (cost and Decimal(cost) != _ONE)
    ):
        raise ValueError("现金代码须与币种一致，单位价值为 1")
    return pos, cost


def _details(db, owner, day):
    """Join by event version so a legacy edit cannot inherit a stale basis."""
    details, changed = {}, set()
    for row in db.execute(
        """SELECT e.payload,d.source,d.cost_price FROM portfolio_events e
           LEFT JOIN g1_position_details d ON e.owner=d.owner AND e.version=d.version
           WHERE e.owner=? AND e.kind='position' ORDER BY e.version""",
        (owner,),
    ):
        pos = json.loads(row["payload"])
        key = pos["instrument"], pos["lot"]
        prior = details.get(key)
        if prior and prior["quantity"] != pos["quantity"] and pos["as_of"][:10] == day:
            changed.add(key)
        details[key] = {
            "quantity": pos["quantity"],
            "source": row["source"] or "portfolio",
            "cost_price": row["cost_price"],
        }
    return details, changed


def _price(value):
    if isinstance(value, (float, int, Decimal)) and not isinstance(value, bool):
        number = Decimal(str(value))
        if number.is_finite() and Decimal("1e-30") <= number <= Decimal("1e30"):
            return number
    return None


def _percent(value, total):
    return value * 100 / total if value is not None and total else None


def _mark(pos, detail, quote, changed, now):
    quantity = Decimal(pos["quantity"])
    cost = Decimal(detail["cost_price"]) if detail["cost_price"] else None
    cash = pos["instrument"] == f"CASH:{pos['currency']}"
    status = quote.get("status", "pending")
    as_of = quote.get("as_of")
    price = previous = None
    reasons = []
    if cash:
        price = previous = cost = _ONE
        status, as_of = "ok", pos["as_of"]
    elif status != "ok":
        reasons.append(quote.get("reason") or "暂无可用行情")
    elif quote.get("instrument") != pos["instrument"] or quote.get("currency") != pos["currency"]:
        status = "error"
        reasons.append("行情工具或币种不匹配")
    elif not quote.get("source"):
        status = "error"
        reasons.append("缺少行情来源")
    else:
        try:
            instant = datetime.fromisoformat(as_of)
            if instant.tzinfo is not None and instant <= now:
                price = _price(quote.get("price"))
                previous = _price(quote.get("previous_close"))
        except (TypeError, ValueError):
            pass
        if price is None:
            status = "error"
            reasons.append("报价或行情时点无效")
        elif previous is None:
            reasons.append("缺少有效前收")
    if cost is None:
        reasons.append("待补成本价")
    if changed:
        reasons.append("今日数量有变，缺少成交明细")
    value = quantity * price if price is not None else None
    basis = quantity * cost if cost is not None else None
    gain = value - basis if value is not None and basis is not None else None
    daily = None
    if price is not None and previous is not None and not changed:
        daily = quantity * (price - previous)
    return {
        **pos,
        "source": detail["source"],
        "is_cash": cash,
        "price_source": "cash" if cash else quote.get("source"),
        "price_as_of": as_of,
        "status": status,
        "reason": "；".join(reasons),
        "cost_price": cost,
        "price": price,
        "previous_close": previous,
        "market_value": value,
        "cost_value": basis,
        "unrealized_pnl": gain,
        "unrealized_pct": _percent(gain, basis),
        "daily_pnl": daily,
        "daily_pct": _percent(daily, previous * quantity if previous else None),
    }


def _totals(currency, rows, changed):
    def total(field):
        if any(row[field] is None for row in rows):
            return None
        return sum((row[field] for row in rows), _ZERO)

    value, basis = total("market_value"), total("cost_value")
    gain = total("unrealized_pnl")
    # A sale to zero disappears from open positions but still affects today's P&L.
    daily = None if changed else total("daily_pnl")
    previous = value - daily if daily is not None else None
    for row in rows:
        row["weight_pct"] = _percent(row["market_value"], value)
        row["contribution_pct"] = _percent(row["daily_pnl"], previous)
    return {
        "currency": currency,
        "market_value": value,
        "cash": sum((row["market_value"] for row in rows if row["is_cash"]), _ZERO),
        "cost_value": basis,
        "unrealized_pnl": gain,
        "unrealized_pct": _percent(gain, basis),
        "daily_pnl": daily,
        "daily_pct": _percent(daily, previous),
        "complete": value is not None,
        "basis_complete": basis is not None,
        "daily_complete": daily is not None,
        "quantity_changed": changed,
    }


def _numbers(row):
    return {k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()}


def _remember(db, owner, day, result):
    """Keep a transient outage from erasing today's mark of the same holdings."""
    stored = db.execute(
        "SELECT payload FROM g1_portfolio_days WHERE owner=? AND day=?", (owner, day)
    ).fetchone()
    if stored:
        prior = json.loads(stored["payload"])
        if prior["version"] == result["version"]:
            if datetime.fromisoformat(prior["as_of"]) > datetime.fromisoformat(result["as_of"]):
                return
            if prior["positions"] == result["positions"]:
                return
            before = sum(p["price"] is not None for p in prior["positions"])
            after = sum(p["price"] is not None for p in result["positions"])
            if before > after:
                return
    db.execute(
        """INSERT INTO g1_portfolio_days VALUES(?,?,?)
           ON CONFLICT(owner,day) DO UPDATE SET payload=excluded.payload""",
        (owner, day, json.dumps(result, ensure_ascii=False, allow_nan=False)),
    )


class G1Portfolio:
    def __init__(self, store: ResearchStore):
        Portfolio(store)
        self.store = store
        with store._access(write=True) as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def submit(self, owner: str, command: PortfolioUpdate) -> dict:
        """One owner, version check and receipt for the entire file."""
        rows = _parse(command)
        digest = fingerprint(command.model_dump(mode="json"))
        with self.store._access(write=True) as db:
            receipt = db.execute(
                "SELECT * FROM portfolio_receipts WHERE owner=? AND request_id=?",
                (owner, command.request_id),
            ).fetchone()
            if receipt:
                if receipt["fingerprint"] != digest:
                    raise Conflict("请求编号已用于其他操作")
                return {"version": receipt["version"], "count": len(rows), "duplicate": True}
            snapshot = _snapshot(db, owner)
            version = snapshot["version"]
            if command.expected_version != version:
                raise Conflict("持仓或收件箱已更新，请刷新后再提交")
            now = datetime.now(UTC)
            details, _ = _details(db, owner, now.date().isoformat())
            seen = set()
            for index, raw in enumerate(rows, start=1):
                try:
                    pos, cost = _position(command, raw, now)
                except ValueError as exc:
                    raise ValueError(f"第 {index} 条持仓无效，{exc}") from None
                key = pos.instrument, pos.lot
                if key in seen:
                    raise ValueError("同一文件不能重复提交同一工具与批次")
                seen.add(key)
                prior = details.get(key)
                if prior and prior["quantity"] == pos.quantity and cost is None:
                    cost = prior["cost_price"]
                event = _event(db, owner, snapshot, pos, now)
                if event is None:
                    if cost == prior["cost_price"] or pos.quantity == "0":
                        continue
                    # Cost-only correction. Keep the legacy position schema unchanged.
                    event = pos.model_dump(
                        mode="json", exclude={"action", "request_id", "expected_version"}
                    )
                    event.update(at=now.isoformat(), as_of=pos.as_of.isoformat())
                version += 1
                db.execute(
                    "INSERT INTO portfolio_events VALUES(?,?,'position',?)",
                    (owner, version, json.dumps(event, ensure_ascii=False)),
                )
                db.execute(
                    "INSERT INTO g1_position_details VALUES(?,?,?,?)",
                    (owner, version, command.format, cost),
                )
            duplicate = version == snapshot["version"]
            db.execute(
                "INSERT INTO portfolio_receipts VALUES(?,?,?,?,?)",
                (owner, command.request_id, digest, version, duplicate),
            )
            return {"version": version, "count": len(rows), "duplicate": duplicate}

    def snapshot(self, owner: str, market: dict, *, now: datetime | None = None) -> dict:
        """Mark declared long quantities at exact instrument prices, grouped by currency."""
        with self.store._access(write=True) as db, localcontext() as context:
            context.prec = 64
            now = now or datetime.now(UTC)
            if now.utcoffset() is None:
                raise ValueError("估值时点须带时区")
            now = now.astimezone(UTC)
            day = now.date().isoformat()
            state = _snapshot(db, owner)
            details, changed = _details(db, owner, day)
            groups = defaultdict(list)
            affected = set()
            for pos in state["positions"]:
                key = pos["instrument"], pos["lot"]
                if key in changed:
                    affected.add(pos["currency"])
                if pos["quantity"] != "0":
                    quote = market.get(pos["instrument"]) or {}
                    groups[pos["currency"]].append(
                        _mark(pos, details[key], quote, key in changed, now)
                    )
            totals = [
                _numbers(_totals(ccy, groups[ccy], ccy in affected)) for ccy in sorted(groups)
            ]
            positions = [_numbers(p) for group in groups.values() for p in group]
            result = {
                "version": state["version"],
                "as_of": now.isoformat(),
                "positions": positions,
                "totals": totals,
                "daily_method": "当日申报数量不变，按前收估算，分币种统计",
            }
            if state["positions"]:
                _remember(db, owner, day, result)
            history = []
            for row in db.execute(
                """SELECT day,payload FROM g1_portfolio_days WHERE owner=? AND day<=?
                   ORDER BY day DESC LIMIT 90""",
                (owner, day),
            ):
                snap = json.loads(row["payload"])
                history.append(
                    {"date": row["day"], "as_of": snap["as_of"], "totals": snap["totals"]}
                )
            return {**result, "history": history[::-1]}

    def refresh_all(self, market: dict, *, now: datetime | None = None) -> None:
        with self.store._access() as db:
            owners = db.execute(
                "SELECT DISTINCT owner FROM portfolio_events WHERE kind='position'"
            ).fetchall()
        for row in owners:
            self.snapshot(row["owner"], market, now=now)
