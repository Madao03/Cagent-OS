"""Opt-in MU exercise. A distinct workspace identity, no collector or external chart."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from . import g1_market
from .desk_store import DeskStore
from .g1_plans import Plans
from .g1_portfolio import G1Portfolio, PortfolioUpdate
from .g4_decisions import Confirm, Decisions, Exercise, Start, Terms
from .g4_guidance import Rule
from .g4_scenarios import Scenario

IDENTITY = "isolated-decision-exercise-04a"
MU = "NASDAQ:MU"
_PRICES = {
    MU: (125.0, 120.0),
    "NASDAQ:NVDA": (146.0, 148.0),
    "NYSE:SPY": (603.0, 601.0),
    "NASDAQ:SOXX": (252.0, 247.0),
    "NASDAQ:QQQ": (526.0, 521.0),
    "OKX:BTC-USDT": (88200.0, 88000.0),
}


class ExerciseMarket:
    """Two synthetic closes for valuation only. No history for live-strategy replay."""

    def __init__(self, path=None):
        self.path = path

    def close(self):
        pass

    def daily_slice(self, now, symbols, count):
        return {}

    def snapshot(self, now):
        market = {}
        for symbol in g1_market.SYMBOLS:
            bars = []
            end = g1_market.last_closed(symbol, now)
            for price in reversed(_PRICES.get(symbol, ())):
                start = (
                    end - timedelta(days=1)
                    if symbol.startswith("OKX:")
                    else g1_market.session(symbol, end.date())[0]
                )
                bars.insert(
                    0,
                    {
                        "opened_at": start.isoformat(),
                        "ends_at": end.isoformat(),
                        "available_at": end.isoformat(),
                        "revision": 1,
                        "open": price,
                        "high": price,
                        "low": price,
                        "close": price,
                        "volume": 1.0,
                    },
                )
                end = g1_market.last_closed(
                    symbol,
                    start - timedelta(seconds=1)
                    if not symbol.startswith("OKX:")
                    else start,
                )
            market[symbol] = dict(
                g1_market._history(symbol, bars),
                source="MU 双批演练 · 合成收盘",
                simulated=True,
                status="ok" if bars else "pending",
                checked_at=now.isoformat(),
                reason="合成样本，仅供演练" if bars else "未配置演练价格",
            )
        g1_market._relative(market)
        return market


def seed(store, clock=None):
    now = (clock() if clock else datetime.now(UTC)).astimezone(UTC)
    book = G1Portfolio(store)
    watches = DeskStore(store)
    desk = SimpleNamespace(
        book=book,
        plans=Plans(store),
        quotes=ExerciseMarket().snapshot,
        clock=lambda: now,
    )
    service = Decisions(store, desk, exercise=True)
    rows = [
        (MU, "美光", "底仓", 40, 92),
        (MU, "美光", "增量仓", 12, 113),
        ("NASDAQ:NVDA", "英伟达", "核心仓", 25, 126),
        ("CASH:USD", "美元", "现金", 5800, None),
        ("OKX:BTC-USDT", "比特币", "现货", "0.03", 83300),
        ("CASH:USDT", "稳定币", "现金", 2200, None),
    ]
    for owner in ("demo-a", "demo-b"):
        book.submit(
            owner,
            PortfolioUpdate(
                expected_version=0,
                request_id="practice-book",
                format="json",
                content=json.dumps(
                    [
                        {
                            "instrument": symbol,
                            "label": label,
                            "lot": lot,
                            "quantity": str(qty),
                            "currency": "USDT" if "USDT" in symbol else "USD",
                            "as_of": (now - timedelta(days=3)).isoformat(),
                            "cost_price": str(cost) if cost else None,
                        }
                        for symbol, label, lot, qty, cost in rows
                    ]
                ),
            ),
        )
        for i, (s, label) in enumerate(
            ((MU, "美光"), ("NASDAQ:NVDA", "英伟达"), ("OKX:BTC-USDT", "比特币"))
        ):
            watches.mutate(
                owner,
                {
                    "action": "watch",
                    "instrument": s,
                    "label": label,
                    "group_name": "模拟组合",
                    "request_id": f"watch-{i}",
                },
                now,
            )
        snap = book.snapshot(owner, desk.quotes(now), now=now)
        lots = {p["lot"]: p["lot_id"] for p in snap["positions"]}
        horizon = (now + timedelta(days=90)).date()
        for index, (s, lot, words, wait, invalid) in enumerate(
            (
                (
                    MU,
                    "底仓",
                    "我愿意等服务器客户验收，短期毛利波动不会改变这笔判断。",
                    "等下季客户验收，核对实际交付和收入确认。",
                    "客户取消订单或验收推迟一个季度。",
                ),
                (
                    MU,
                    "增量仓",
                    "这笔加仓押的是高带宽存储器放量能抬升毛利率。",
                    "下一季调整后毛利率指引中点低于 58% 时重新核对。",
                    "若毛利率指引跌破预期，复核产品结构与成本。",
                ),
                (
                    "NASDAQ:NVDA",
                    "核心仓",
                    "订单增长需要转化成收入，再考虑调整仓位。",
                    "下一次业绩会核对交付。",
                    "订单取消或交付持续推迟。",
                ),
                (
                    "OKX:BTC-USDT",
                    "现货",
                    "保持小仓位，等周线确认趋势。",
                    "周末复查量能与前高。",
                    "周线趋势转弱。",
                ),
            )
        ):
            at = now - timedelta(minutes=20 - index)
            terms = Terms(
                thesis=words,
                waiting_for=wait,
                disproof=invalid,
                horizon=horizon,
                benchmark="NYSE:SPY" if s.startswith("NASDAQ:") else "现金",
                review_on=None
                if index == 1
                else (now + timedelta(days=(60, 30, 21, 7)[index])).date(),
                rule=Rule(quarter="FY2027Q2", threshold="58") if index == 1 else None,
                scenario=Scenario(
                    valuation=132,
                    bear=125,
                    target=147,
                    bull=165,
                    stop=108,
                    buy_cost="0.1",
                    exit_cost="0.1",
                    slippage="0.4",
                    gap=4,
                    risk_budget=600,
                    unit=1,
                    theme_room=180,
                    cash_pct="0.6",
                    replacement="NASDAQ:NVDA",
                    replacement_target=160,
                    replacement_cost="0.4",
                )
                if index == 1
                else Scenario(),
            )
            start = service.submit(
                owner,
                Start(
                    action="start",
                    request_id=f"initial-{index}",
                    expected_version=0,
                    instrument=s,
                    lot_id=lots[lot],
                    book_version=snap["version"],
                    words=words,
                    intent="hold",
                    terms=terms,
                ),
                at=at,
            )
            decision = service.submit(
                owner,
                Confirm(
                    action="confirm",
                    request_id=f"final-{index}",
                    plan=start["plan"],
                    choice="hold",
                    expected_version=1,
                    book_version=snap["version"],
                    terms=terms,
                    reason="演练中的事前判断。",
                ),
                at=at + timedelta(seconds=1),
            )
            if index == 1:
                service.submit(
                    owner,
                    Exercise(
                        action="exercise",
                        request_id="prior-guidance",
                        case="base",
                        plan=decision["plan"],
                        expected_version=2,
                    ),
                    at=now - timedelta(minutes=3),
                )
