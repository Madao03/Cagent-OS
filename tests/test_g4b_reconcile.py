"""Isolated execution replays for a single simulated lot and decision revision."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research.g4b_reconcile import project

START = datetime(2026, 12, 23, tzinfo=UTC)


def _at(minutes):
    return START + timedelta(minutes=minutes)


def _event(kind, event_id, minute, *, arrived=None, **details):
    receipt = minute if arrived is None else arrived
    return {
        "kind": kind,
        "event_id": event_id,
        "at": _at(minute).isoformat(),
        "ingested_at": _at(receipt).isoformat(),
        "seq": receipt,
        **details,
    }


def _order(event_id="O", minute=1, **changes):
    terms = {"side": "sell", "qty": "10", "price": "100"}
    return _event("order", event_id, minute, **(terms | changes))


def _fill(event_id="F1", minute=2, **changes):
    terms = {"order_id": "O", "qty": "4", "price": "101", "fee": "0.1"}
    return _event("fill", event_id, minute, **(terms | changes))


def _run(events, opening="10", *, at=60, known=60):
    return project(events, opening=opening, at=_at(at), known_at=_at(known))


def test_btc05_self_report_stays_pending_after_timeout_and_until_both_checks():
    events = [
        _event("intent", "chat1", 1, note="准备手动减仓，先等等"),
        _event("self_report", "chat2", 8, note="已手动卖了后加的那笔"),
        _event("timeout", "sync", 11, note="查询超时"),
    ]
    assert _run(events, at=2)["state"] == "none"
    pending = _run(events)
    assert pending["state"] == "pending" and pending["pending"]
    assert pending["balance"] is None and pending["position"] == "10"
    assert not pending["orders"] and not pending["fills"]
    assert any("超时" in msg for msg in pending["gaps"])
    balance = _event("balance", "B", 12, qty="6")
    reports = [_order(minute=6, arrived=13), _fill(minute=7, arrived=14)]
    assert _run(events + [balance])["pending"]
    assert _run(events + reports)["pending"]
    resolved = _run(events + [balance] + reports)
    assert resolved["reconciled"] and not resolved["pending"]
    assert resolved["position"] == "6" and not resolved["gaps"]


def test_older_fill_in_same_import_cannot_confirm_a_new_claim():
    events = [
        _order(),
        _fill(arrived=10, seq=2),
        _event("self_report", "chat", 3, arrived=10, seq=3, note="又手动减了一笔"),
        _event("balance", "B", 4, arrived=10, seq=4, qty="6"),
    ]
    state = _run(events)
    assert state["difference"] == "0" and state["pending"]
    assert not state["reconciled"] and state["sold"] == "4"


def test_btc06_partial_sell_then_cancel_after_deduplication():
    # The service resolves duplicates in the owner/account/venue namespace.
    events = [_order(), _fill(), _event("cancel", "C", 3, order_id="O", qty="6")]
    before = deepcopy(events)
    partial = _run(events, at=2)
    assert partial["state"] == "partial" and partial["orders"][0]["remaining"] == "6"
    end = _run(events)
    assert events == before and end == _run(list(reversed(events)))
    assert end["state"] == "cancelled" and end["filled"] == end["sold"] == "4"
    assert end["position"] == "6" and end["bought"] == "0"
    assert end["fills"] == [{**events[1], "side": "sell"}]
    order = end["orders"][0]
    assert order["cancelled"] == order["unfilled"] == "6"
    assert order["remaining"] == "0"
    assert order["average_price"] == "101" and order["price_difference"] == "1"


def test_btc07_waiting_and_terminal_price_are_never_fills():
    day = 24 * 60
    events = [
        _order(side="buy", expires_at=_at(7 * day).isoformat()),
        _event("outcome", "end1", 28 * day, price="119", low="102"),
    ]

    def replay(minute):
        return _run(events, opening="0", at=minute, known=28 * day)

    assert replay(7 * day - 1)["state"] == "open"
    assert replay(7 * day)["state"] == "expired"
    end = replay(28 * day)
    assert end["filled"] == end["position"] == "0" and not end["fills"]
    order = end["orders"][0]
    assert order["remaining"] == "0" and order["unfilled"] == "10"
    assert order["average_price"] is order["price_difference"] is None


def test_late_fill_and_replacement_use_occurrence_and_knowledge_cutoffs():
    booking = _order()
    late = _fill(minute=2, arrived=20)
    check = _event("balance", "B1", 4, qty="6")
    cancel = _event("cancel", "C", 3, order_id="O")
    events = [booking, cancel, check, late]
    before = _run(events, at=4, known=19)
    assert before["state"] == "mismatch" and before["difference"] == "-4"
    assert before["position"] == "10" and before["balance"] == "6"
    assert not before["fills"] and before["gaps"]
    after = _run(events, at=4, known=20)
    assert after["state"] == "cancelled" and after["difference"] == "0"
    assert after["position"] == "6" and after["reconciled"]
    assert _run(events, at=1, known=20)["position"] == "10"
    # After folding a visible correction, only its replacement enters the ledger.
    newer = _fill("F2", 2, arrived=30, qty="3", replaces="F1")
    corrected = _run([booking, cancel, check, newer], at=4, known=30)
    assert corrected["sold"] == "3" and corrected["position"] == "7"
    assert corrected["difference"] == "-1" and corrected["state"] == "mismatch"
    assert not corrected["reconciled"] and after == _run(events, at=4, known=20)


def test_snapshots_compare_at_their_own_instant_without_rebasing():
    events = [
        _order(),
        _event("balance", "B1", 2, qty="6"),
        _fill(minute=2, arrived=4),
        _fill("F2", 5, qty="1"),
        _event("balance", "B2", 6, qty="5"),
    ]
    now = _run(events, at=5)
    assert now["position"] == "5" and now["balance"] == "6"
    assert now["balance_at"] == _at(2).isoformat()
    assert now["difference"] == "0" and not now["reconciled"]
    assert _run(events)["position"] == "5" and _run(events)["reconciled"]
    unknown = _run([events[1]], opening=None)
    assert unknown["position"] is unknown["difference"] is None
    assert not unknown["reconciled"] and unknown["gaps"]


def test_rejection_expiry_and_partial_cancellation_release_only_unfilled_units():
    events = [
        _order(),
        _event("reject", "R", 2, order_id="O"),
        _order("P", 3, expires_at=_at(5).isoformat()),
        _fill(minute=4, order_id="P"),
        _event("expire", "E", 5, order_id="P", qty="6"),
        _order("Q", 6, qty="6"),
        _event("cancel", "C", 7, order_id="Q", qty="2"),
        _order("S", 8, qty="2"),
        _fill("F2", 9, order_id="S", qty="2"),
    ]
    result = _run(events)
    assert result["state"] == "mixed" and result["position"] == "4"
    assert [o["state"] for o in result["orders"]] == [
        "rejected",
        "expired",
        "open",
        "filled",
    ]
    assert result["orders"][2]["remaining"] == "4"
    assert _run([e for e in events if e["kind"] != "expire"]) == result


def test_decimal_weighting_zero_and_missing_fees_are_distinct():
    events = [
        _order(side="buy", price=None, qty="0.000000000004"),
        _fill(qty="0.000000000001", price="100", fee="0"),
        _fill("F2", 3, qty="0.000000000003", price="102", fee="0"),
    ]
    result = _run(events, opening="0")
    assert result["position"] == result["bought"] == "0.000000000004"
    assert result["fees"] == "0" and not result["gaps"]
    assert result["orders"][0]["average_price"] == "101.5"
    assert result["orders"][0]["price_difference"] is None
    del events[1]["fee"]
    missing = _run(events, opening="0")
    assert missing["fees"] is None and missing["gaps"]
    assert missing["position"] == result["position"]


def test_closed_sell_can_be_funded_by_filled_buys_in_the_same_lot():
    events = [
        _order("B", side="buy", qty="3"),
        _fill("F1", 2, order_id="B", qty="3", fee="0.25"),
        _order("S", 3, qty="3"),
        _fill("F2", 4, order_id="S", qty="3", fee="0.01"),
        _event("balance", "A", 5, qty="0"),
    ]
    state = _run(events, opening="0")
    assert state["bought"] == state["sold"] == "3"
    assert state["position"] == "0" and state["fees"] == "0.26"
    assert state["reconciled"] and state["state"] == "filled"
    with pytest.raises(ValueError, match="本批次"):
        _run([events[0], *events[2:]], opening="0")


@pytest.mark.parametrize(
    "events",
    [
        [_fill()],
        [_order(), _fill(order_id="wrong")],
        [_order(), _fill(minute=0)],
        [_order(), _fill(qty="11")],
        [_order(), _fill(), _event("cancel", "C", 3, order_id="O", qty="7")],
        [_order(), _event("cancel", "C", 2, order_id="O"), _fill(minute=3)],
        [_order(), _fill(), _event("reject", "R", 3, order_id="O")],
        [_order(), _event("reject", "R", 2, order_id="O", qty="9")],
        [_order(), _event("reject", "R", 2, order_id="O"), _fill(minute=3)],
        [_order(expires_at=_at(2).isoformat()), _fill()],
        [_order(expires_at=_at(4).isoformat()), _event("expire", "E", 2, order_id="O")],
        [_order(qty="11")],
        [_order(), _order("P", 2, qty="1")],
        [_order(), _fill(qty="10"), _order("P", 3, qty="1")],
    ],
)
def test_invalid_reports_do_not_create_impossible_holdings(events):
    with pytest.raises(ValueError):
        _run(events)


def test_cannot_sell_another_lot_or_use_a_balance_to_invent_capacity():
    for opening in ("0", None):
        with pytest.raises(ValueError, match="本批次"):
            _run([_event("balance", "B", 0, qty="10"), _order()], opening=opening)
