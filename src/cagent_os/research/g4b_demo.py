"""Opt-in BTC execution exercise. All prices are synthetic normalized indices."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from . import g1_market
from .desk_store import DeskStore
from .g1_plans import Plans
from .g1_portfolio import G1Portfolio, PortfolioUpdate
from .g4_decisions import Confirm, Decisions, Start, Terms
from .g4b_import import Batch
from .g4b_ledger import Ledger

IDENTITY = "isolated-execution-exercise-04b"
BTC = "OKX:BTC-USDT"
ETH = "OKX:ETH-USDT"
_FIXTURE = Path(__file__).resolve().parents[3] / "examples/phase4b/btc.json"
_DAY = timedelta(days=1)
_MINUTE = timedelta(minutes=1)
_LABEL = "BTC 现货 · 归一化指数演练"


class ExerciseMarket:
    """Opening and closing marks for the rehearsal. No feed or strategy history."""

    def __init__(self, path=None, *, deadline=None):
        self.path = path
        self.deadline = deadline

    def close(self):
        pass

    def daily_slice(self, now, symbols, count):
        return {}

    def snapshot(self, now):
        opening = self.deadline is not None and now < self.deadline
        prices = {BTC: 105, ETH: 50} if opening else {BTC: 119, ETH: 55}
        market = {}
        for symbol in g1_market.SYMBOLS:
            bars = []
            if symbol in prices:
                end = g1_market.last_closed(symbol, now)
                bars.append(
                    {
                        "opened_at": (end - _DAY).isoformat(),
                        "ends_at": end.isoformat(),
                        "available_at": end.isoformat(),
                        "revision": 1,
                        **dict.fromkeys(
                            ("open", "high", "low", "close"), prices[symbol]
                        ),
                        "volume": 0,
                    }
                )
            market[symbol] = dict(
                g1_market._history(symbol, bars),
                source="现货演练 · 合成收盘",
                adjustment="归一化指数",
                simulated=True,
                status="ok" if bars else "pending",
                checked_at=now.isoformat(),
                reason="仅供演练" if bars else "未配置演练价格",
            )
        g1_market._relative(market)
        return market


def _book_update(as_of):
    positions = [
        {"instrument": BTC, "label": _LABEL, "lot": lot, "quantity": qty}
        for lot, qty in (
            ("底仓", "20"),
            ("后加仓", "10"),
            ("增量仓", "10"),
            ("晚到回报仓", "10"),
        )
    ]
    positions.append(
        {
            "instrument": "CASH:USDT",
            "label": "演练现金",
            "lot": "现金",
            "quantity": "1000",
        }
    )
    for row in positions:
        row.update(currency="USDT", as_of=as_of.isoformat())
    return PortfolioUpdate(
        expected_version=0,
        request_id="btc-book",
        format="json",
        content=json.dumps(positions, ensure_ascii=False),
    )


def _report(kind, ref, at, *, received=None, **data):
    return received or at, {"kind": kind, "event_id": ref, "at": at.isoformat(), **data}


def _cases(now, start, end):
    # Only "given" enters the exercise. Some baselines describe later outcomes,
    # so keep the original commitments separate from those observations.
    sample = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    given = {row["id"]: row["given"] for row in sample["cases"]}
    recent = now - timedelta(hours=2)
    horizon = (recent + 28 * _DAY).date()
    claim = given["BTC05"]
    reports = [
        _report(
            kind,
            event["id"],
            now + event["published_min"] * _MINUTE,
            received=now + event["ingested_min"] * _MINUTE,
            note=event["body"],
        )
        for kind, event in zip(
            ("intent", "self_report", "timeout"), claim["events"], strict=True
        )
    ]
    yield (
        "BTC05",
        "后加仓",
        "reduce",
        recent,
        Terms(
            thesis="BTC05 · " + claim["baseline"],
            waiting_for=claim["rule"],
            horizon=horizon,
            execution={"side": "sell"},
        ),
        reports,
    )

    partial = given["BTC06"]
    fill, repeated, cancel = partial["events"]
    # The fixture specifies quantity only. Label the illustrative price and
    # leave fees unknown. The second sighting retains the original trade time.
    first, original = _report(
        "fill",
        fill["fill_id"],
        now + fill["published_min"] * _MINUTE,
        received=now + fill["ingested_min"] * _MINUTE,
        order_id="O6",
        qty=str(fill["qty"]),
        price="118",
        note=fill["body"] + "演练补充成交指数 118。",
    )
    yield (
        "BTC06",
        "增量仓",
        "reduce",
        recent,
        Terms(
            thesis="BTC06 · 只减增量仓 10 个演练单位，底仓单独保留。",
            waiting_for=partial["rule"],
            horizon=horizon,
            execution={"side": "sell", "qty": "10"},
        ),
        [
            _report(
                "order",
                "O6",
                now - 45 * _MINUTE,
                side="sell",
                qty="10",
                note=partial["baseline"],
            ),
            (first, original),
            (now + repeated["ingested_min"] * _MINUTE, original),
            _report(
                "cancel",
                cancel["id"],
                now + cancel["published_min"] * _MINUTE,
                received=now + cancel["ingested_min"] * _MINUTE,
                order_id="O6",
                qty="6",
                note=cancel["body"],
            ),
        ],
    )

    wait = given["BTC07"]
    (result,) = wait["events"]
    expiry = start + 7 * _DAY
    # Pin the sample's relative publication to the exact UTC review boundary.
    reported = end + (result["ingested_min"] - result["published_min"]) * _MINUTE
    yield (
        "BTC07",
        None,
        "wait",
        start,
        Terms(
            thesis="BTC07 · 最多等七天，归一化指数回踩 100 时考虑买入 10 个单位。",
            waiting_for=wait["rule"],
            horizon=end.date(),
            benchmark="演练现货篮子",
            unchanged="持有 1000 单位演练现金，期间净收益率按 0% 计算。",
            execution={
                "side": "buy",
                "qty": "10",
                "price": "100",
                "capital": "1000",
                "expires_on": expiry.date(),
            },
            scenario={"cash_pct": "0"},
        ),
        [
            _report(
                "order",
                "O7",
                start + timedelta(seconds=1),
                side="buy",
                qty="10",
                price="100",
                expires_at=expiry.isoformat(),
            ),
            _report(
                "expire",
                "E7",
                expiry,
                order_id="O7",
                qty="10",
                note="七天等待期结束，未成交。",
            ),
            _report(
                "outcome",
                result["id"],
                end,
                received=reported,
                price="119",
                low="102",
                note=result["body"],
            ),
        ],
    )

    # Additional synthetic case. The balance is visible at review, but F8 is not.
    yield (
        "BTC08",
        "晚到回报仓",
        "reduce",
        start,
        Terms(
            thesis="BTC08 · 若指数走高，减少本批 4 个单位，保留其余仓位。",
            waiting_for="按成交回报和该批次余额复核。",
            horizon=end.date(),
            benchmark=ETH,
            execution={
                "side": "sell",
                "qty": "4",
                "price": "114",
                "benchmark_cost": "0.5",
            },
            scenario={"cash_pct": "0", "exit_cost": "0.5"},
        ),
        [
            _report("order", "O8", start + _DAY, side="sell", qty="4", price="114"),
            _report("balance", "B8", end - _DAY, qty="6", note="该批次已核余量为 6。"),
            _report("outcome", "END8", end, price="119", benchmark_price="55"),
            _report(
                "fill",
                "F8",
                end - 2 * _DAY,
                received=end + 8 * _MINUTE,
                order_id="O8",
                qty="4",
                price="115",
                fee="1",
                note="补录期末前两天的成交回报。",
            ),
        ],
    )


def seed(store, clock=None):
    now = (clock() if clock else datetime.now(UTC)).astimezone(UTC)
    # The cutoff leaves room for the late receipt even at a midnight launch.
    end = (now - 12 * _MINUTE).replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - 28 * _DAY
    book = G1Portfolio(store)
    watches = DeskStore(store)
    desk = SimpleNamespace(
        book=book,
        plans=Plans(store),
        clock=lambda: now,
        quotes=ExerciseMarket(deadline=end).snapshot,
    )
    decisions = Decisions(store, desk, exercise=True)
    ledger = Ledger(store)
    update = _book_update(start - _DAY)
    cases = list(_cases(now, start, end))
    for owner in ("demo-a", "demo-b"):
        book.submit(owner, update)
        watches.mutate(
            owner,
            {
                "action": "watch",
                "instrument": BTC,
                "label": _LABEL,
                "group_name": "模拟组合",
                "request_id": "btc-watch",
            },
            start,
        )
        snap = book.snapshot(owner, desk.quotes(start), now=start)
        lots = {row["lot"]: row["lot_id"] for row in snap["positions"]}
        for code, lot, choice, confirmed_at, terms, reports in cases:
            proposal = decisions.submit(
                owner,
                Start(
                    action="start",
                    request_id=f"{code}-start",
                    expected_version=0,
                    instrument=BTC,
                    lot_id=lots[lot] if lot else None,
                    book_version=snap["version"],
                    words=terms.thesis,
                    intent=choice,
                    terms=terms,
                ),
                at=confirmed_at - _MINUTE,
            )
            plan = decisions.submit(
                owner,
                Confirm(
                    action="confirm",
                    request_id=f"{code}-confirm",
                    plan=proposal["plan"],
                    expected_version=proposal["version"],
                    book_version=snap["version"],
                    choice=choice,
                    terms=terms,
                    reason=terms.waiting_for,
                ),
                at=confirmed_at,
            )
            version = 0
            for index, (received, event) in enumerate(reports):
                batch = Batch(
                    request_id=f"{code}-receipt-{index}",
                    expected_version=version,
                    plan=plan["plan"],
                    revision=plan["revision"],
                    account="paper",
                    venue="OKX",
                    format="manual",
                    content=json.dumps(event, ensure_ascii=False),
                )
                version = ledger.submit(owner, batch, at=received)["version"]
