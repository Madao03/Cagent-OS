"""Replay one simulated lot from its frozen opening and visible execution reports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, localcontext


def _number(value: Decimal | None) -> str | None:
    if value is None:
        return None
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _time(value: str | datetime) -> datetime:
    return datetime.fromisoformat(value) if isinstance(value, str) else value


@dataclass
class _Order:
    ticket: dict
    filled: Decimal = Decimal(0)
    cancelled: Decimal = Decimal(0)
    gross: Decimal = Decimal(0)
    closed: str | None = None

    @property
    def unfilled(self) -> Decimal:
        return Decimal(self.ticket["qty"]) - self.filled

    @property
    def remaining(self) -> Decimal:
        return Decimal(0) if self.closed else self.unfilled - self.cancelled

    def expired(self, at: datetime) -> bool:
        expiry = self.ticket.get("expires_at")
        return bool(expiry and _time(expiry) <= at)

    def apply(self, event: dict, at: datetime) -> None:
        kind = event["kind"]
        if self.closed:
            raise ValueError("委托已经结束，请核对回报发生时间")
        if kind == "expire":
            if self.ticket.get("expires_at") and not self.expired(at):
                raise ValueError("委托尚未到期")
        elif self.expired(at):
            raise ValueError("回报发生时委托已到期")

        qty = Decimal(event["qty"]) if event.get("qty") is not None else self.remaining
        if not 0 < qty <= self.remaining:
            raise ValueError("回报数量超过委托剩余量")
        if kind == "fill":
            self.filled += qty
            self.gross += qty * Decimal(event["price"])
            if not self.remaining:
                self.closed = "filled" if not self.cancelled else "cancelled"
        elif kind == "cancel":
            self.cancelled += qty
            if not self.remaining:
                self.closed = "cancelled"
        elif kind in {"reject", "expire"}:
            if qty != self.remaining:
                raise ValueError("拒绝或到期须与全部剩余量一致")
            if kind == "reject" and (self.filled or self.cancelled):
                raise ValueError("已有成交或撤销，不能整笔拒绝")
            self.closed = "rejected" if kind == "reject" else "expired"
        else:
            raise ValueError("未知的模拟回报类型")

    def summary(self, at: datetime) -> dict:
        state = self.closed or ("partial" if self.filled else "open")
        if not self.closed and self.expired(at):
            state = "expired"
        average = (
            (self.gross / self.filled).quantize(Decimal("1e-12"))
            if self.filled
            else None
        )
        reference = self.ticket.get("price")
        difference = None
        if average is not None and reference is not None:
            difference = average - Decimal(reference)
        return {
            "order_id": self.ticket["event_id"],
            "side": self.ticket["side"],
            "qty": self.ticket["qty"],
            "price": reference,
            "expires_at": self.ticket.get("expires_at"),
            "state": state,
            "filled": _number(self.filled),
            "cancelled": _number(self.cancelled),
            "unfilled": _number(self.unfilled),
            "remaining": "0" if state == "expired" else _number(self.remaining),
            "average_price": _number(average),
            "price_difference": _number(difference),
        }


def _check_sell(orders, position, ticket, at):
    # An open sell ties up this lot only, until cancellation or expiry.
    reserved = sum(
        order.remaining
        for order in orders.values()
        if order.ticket["side"] == "sell" and not order.expired(at)
    )
    if position is None or Decimal(ticket["qty"]) + reserved > position:
        raise ValueError("本批次可卖数量不足或期初数量未知")


def _visible(events, at, known_at):
    rows = [
        event
        for event in events
        if _time(event["at"]) <= at and _time(event["ingested_at"]) <= known_at
    ]
    # A snapshot includes all activity at its instant. The receipt sequence
    # breaks ties among reports that share both an instant and an event class.
    priority = {"order": 0, "fill": 1, "balance": 3}
    return sorted(
        rows, key=lambda e: (_time(e["at"]), priority.get(e["kind"], 2), e["seq"])
    )


def _evidence_after(claim, fills):
    # An earlier trade can corroborate the claim if its receipt arrived later.
    # Break receipt ties within one import so an old fill isn't reused.
    when = _time(claim["at"])
    received = (_time(claim["ingested_at"]), claim["seq"])
    return any(
        _time(f["at"]) >= when or (_time(f["ingested_at"]), f["seq"]) > received
        for f in fills
    )


def project(events, *, opening: str | None, at: datetime, known_at: datetime) -> dict:
    """Replay validated, deduplicated reports after selecting visible corrections.

    The caller scopes one owner, account, venue, lot and decision revision.
    Checkpoints compare against the ledger at their own effective time and
    never reset the ledger. Late reports can therefore resolve old differences.
    """
    # Exact products of two 28-digit inputs plus accumulation.
    with localcontext(Context(prec=72)):
        return _replay(_visible(events, at, known_at), opening, at)


def _replay(events, opening, at):
    orders = {}
    fills = []
    position = Decimal(opening) if opening is not None else None
    bought = sold = fees = Decimal(0)
    balance = balance_at = difference = None
    claim = timeout = last_fill = None
    for event in events:
        kind = event["kind"]
        when = _time(event["at"])
        if kind in {"intent", "outcome"}:
            continue
        if kind == "self_report":
            claim = event
        elif kind == "timeout":
            timeout = when
        elif kind == "balance":
            balance, balance_at = Decimal(event["qty"]), when
            difference = balance - position if position is not None else None
        elif kind == "order":
            if event["side"] == "sell":
                _check_sell(orders, position, event, when)
            orders[event["event_id"]] = _Order(event)
        else:
            order = orders.get(event.get("order_id"))
            if not order:
                raise ValueError("回报发生时找不到本批次对应的委托")
            order.apply(event, when)
            if kind != "fill":
                continue
            side = order.ticket["side"]
            fills.append({**event, "side": side})
            last_fill = when
            qty = Decimal(event["qty"])
            if side == "sell":
                sold += qty
            else:
                bought += qty
            if position is not None:
                position += qty if side == "buy" else -qty
            if fees is not None:
                fees = (
                    fees + Decimal(event["fee"])
                    if event.get("fee") is not None
                    else None
                )

    gaps = []
    if position is None:
        gaps.append("缺本批次期初数量，无法重建余量")
    if difference:
        gaps.append(
            f"本批次余额与当时成交流水推算余量相差 {_number(difference)}，请核对"
        )
    if fees is None:
        gaps.append("缺成交费用")
    matched = difference == 0 and (last_fill is None or balance_at >= last_fill)
    pending = False
    if claim:
        if not _evidence_after(claim, fills):
            pending = True
            gaps.append("自报待核，缺对应的成交回报")
        if not matched or balance_at < _time(claim["at"]):
            pending = True
            gaps.append("自报待核，缺相符的最新余额")
    if timeout and (not balance_at or balance_at < timeout):
        pending = True
        gaps.append("核对超时，缺最新余额")

    summaries = [order.summary(at) for order in orders.values()]
    states = {order["state"] for order in summaries}
    state = next(iter(states), "none") if len(states) <= 1 else "mixed"
    if difference:
        state = "mismatch"
    elif pending:
        state = "pending"
    return {
        "state": state,
        "orders": summaries,
        "fills": fills,
        "opening": opening,
        "position": _number(position),
        "bought": _number(bought),
        "sold": _number(sold),
        "filled": _number(bought + sold),
        "fees": _number(fees),
        "balance": _number(balance),
        "balance_at": balance_at.isoformat() if balance_at else None,
        "difference": _number(difference),
        "reconciled": matched and not pending,
        "pending": pending,
        "gaps": gaps,
    }
