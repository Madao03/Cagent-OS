"""Isolated simulated inputs. No store, clock, account or provider required."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from cagent_os.research.g4b_import import Batch, Event, parse

SCOPE = {
    "request_id": "paste-1",
    "expected_version": 3,
    "plan": 2,
    "revision": 1,
    "account": "paper-a",
    "venue": "demo",
}
AT = "2026-11-01T09:00:00+08:00"
ORDER = {"kind": "order", "event_id": "O6", "at": AT, "qty": "10", "side": "sell"}
FILL = {
    "kind": "fill",
    "event_id": "F1",
    "at": "2026-11-01T01:02:00Z",
    "order_id": "O6",
    "qty": "4",
    "price": "105",
}


def read(data, fmt="json"):
    text = data if isinstance(data, str) else json.dumps(data)
    return parse(Batch(**SCOPE, format=fmt, content=text))


def test_btc05_manual_intent_claim_and_timeout_never_imply_fill():
    for kind, note in (
        ("intent", "我准备手动减仓，先等等。"),
        ("self_report", "我已经手动卖了后加的那笔。"),
        ("timeout", "账户查询超时。"),
    ):
        row = {"kind": kind, "event_id": kind, "at": AT, "note": note}
        (event,) = read(row, "manual")
        assert event.note == note and event.kind == kind
        assert event.qty is event.price is event.fee is event.order_id is None
        for addition in (
            {"qty": "1"},
            {"order_id": "O6"},
            {"price": "10"},
            {"note": " "},
        ):
            with pytest.raises(ValueError):
                read(row | addition, "manual")


def test_btc06_csv_and_json_preserve_duplicate_for_scoped_ledger_check():
    csv = (
        "\ufeffkind,event_id,at,side,order_id,qty,price,fee,expires_at,note\r\n"
        f"order,O6,{AT},sell,,10,,, ,\r\n"
        "fill,F1,2026-11-01T01:02:00Z,,O6,4,105,,,\r\n"
        "fill,F1,2026-11-01T09:02:00+08:00,,O6,4.0,105.00,,,\r\n"
        'cancel,C6,2026-11-01T01:03:00Z,,O6,6,,,,"剩余 6, 已撤"\r\n'
    )
    cancel = {
        "kind": "cancel",
        "event_id": "C6",
        "at": "2026-11-01T01:03:00Z",
        "order_id": "O6",
        "qty": "6",
        "note": "剩余 6, 已撤",
    }
    events = read(csv, "csv")
    assert events == read([ORDER, FILL, FILL, cancel])
    order, fill, duplicate, end = events
    assert order.at == datetime(2026, 11, 1, 1, tzinfo=UTC)
    assert order.at.tzinfo is UTC and order.expires_at is None
    assert fill.model_dump(mode="json") == duplicate.model_dump(mode="json")
    assert fill.fee is None and end.qty == Decimal(6)


def test_btc07_limit_wait_expiry_and_outcome_are_distinct():
    deadline = "2026-11-08T09:00:00+08:00"
    order, expired, outcome = read(
        [
            ORDER | {"side": "buy", "price": "100", "expires_at": deadline},
            {"kind": "expire", "event_id": "E1", "order_id": "O6", "at": deadline},
            {
                "kind": "outcome",
                "event_id": "D28",
                "at": "2026-11-29T01:00:00Z",
                "price": "119",
                "low": "102",
            },
        ]
    )
    assert order.expires_at == expired.at and expired.qty is None
    assert (order.price, outcome.low, outcome.price) == (100, 102, 119)
    assert outcome.benchmark_price is None
    assert outcome.benchmark_cost is None


def test_benchmark_round_trip_cost_is_optional_per_unit_and_allows_zero():
    row = {"kind": "outcome", "event_id": "D28", "at": AT, "benchmark_price": "102"}
    first, second = read(
        [row, row | {"event_id": "D28B", "replaces": "D28", "benchmark_cost": "0"}]
    )
    assert first.benchmark_cost is None
    assert second.benchmark_cost == Decimal(0)


def test_small_values_and_explicit_zero_survive_storage_and_replay():
    balance, corrected, reject = read(
        [
            {"kind": "balance", "event_id": "B", "at": AT, "qty": "0"},
            FILL
            | {
                "event_id": "F2",
                "replaces": "F1",
                "price": "0.000000000001",
                "qty": "1234567890123456.123456789012",
                "fee": "0",
            },
            {"kind": "reject", "event_id": "R", "at": AT, "order_id": "O2"},
        ]
    )
    assert balance.qty == corrected.fee == Decimal(0) and reject.qty is None
    assert corrected.replaces == "F1" and isinstance(corrected.price, Decimal)
    assert corrected.qty == Decimal("1234567890123456.123456789012")
    assert corrected.model_dump(mode="json")["price"] == "0.000000000001"
    assert Event.model_validate_json(corrected.model_dump_json()) == corrected


@pytest.mark.parametrize(
    "value",
    [
        False,
        1,
        1.23,
        "-0",
        "+4",
        " 4 ",
        "04",
        "1e-8",
        "NaN",
        "Inf",
        "４",
        "0.0000000000001",
        "10000000000000000",
    ],
)
def test_amounts_require_unsigned_decimal_strings_and_valid_precision(value):
    with pytest.raises(ValueError, match="第 2 条 qty"):
        read([ORDER, FILL | {"qty": value}])


@pytest.mark.parametrize(
    "change",
    [
        {"at": 1793494800},
        {"at": "1793494800"},
        {"at": "2026-11-01T01:00:00"},
        {"at": "2026-11-31T01:00:00Z"},
        {"at": "2026-11-01T01:00:00.0000001Z"},
        {"at": "0001-01-01T00:00:00+08:00"},
        {"event_id": ""},
        {"order_id": " "},
        {"replaces": "F1"},
        {"qty": "0"},
        {"fee": "-1"},
        {"price": "0"},
        {"price": None},
        {"side": "sell"},
        {"kind": "live"},
        {"note": "a" * 2001},
    ],
)
def test_invalid_fill_rejects_whole_batch(change):
    with pytest.raises(ValueError):
        read([ORDER, FILL | change])


@pytest.mark.parametrize(
    "row",
    [
        ORDER | {"expires_at": AT},
        ORDER | {"expires_at": "2026-11-02"},
        ORDER | {"side": None},
        ORDER | {"fee": "0"},
        ORDER | {"replaces": "O0"},
        FILL | {"benchmark_cost": "1"},
        {"kind": "outcome"},
        {"kind": "outcome", "benchmark_cost": "1"},
        {"kind": "outcome", "benchmark_cost": 0, "price": "100"},
        {"kind": "outcome", "low": "0"},
        {"kind": "outcome", "price": "100", "benchmark_price": "0"},
        {"kind": "balance"},
        {"kind": "balance", "qty": "1", "side": "buy"},
        {"kind": "cancel", "qty": "6"},
        {"kind": "reject"},
        {"kind": "expire", "order_id": "O6", "qty": "0"},
    ],
)
def test_incompatible_or_missing_fields(row):
    with pytest.raises(ValueError):
        read([{"event_id": "E1", "at": AT} | row])


@pytest.mark.parametrize(
    "field",
    [
        "owner",
        "account",
        "venue",
        "plan",
        "revision",
        "lot_id",
        "instrument",
        "received_at",
        "known_at",
        "ingested_at",
        "api_key",
    ],
)
def test_event_cannot_supply_scope_or_system_receipt_time_even_if_blank(field):
    for fmt, data in [
        ("json", [FILL | {field: None}]),
        ("manual", FILL | {field: ""}),
        ("csv", f"kind,event_id,at,qty,{field}\nbalance,B1,{AT},1,"),
    ]:
        with pytest.raises(ValueError):
            read(data, fmt)


@pytest.mark.parametrize(
    ("fmt", "data"),
    [
        ("csv", f"kind,event_id,at,qty,qty\nbalance,B1,{AT},1,2"),
        ("csv", f"kind,event_id,at,qty\nbalance,B1,{AT}"),
        ("csv", f"kind,event_id,at,qty\nbalance,B1,{AT},1,"),
        ("csv", f'kind,event_id,at,qty\nbalance,B1,{AT},"1'),
        ("csv", "kind,event_id,at,qty\n"),
        (
            "json",
            f'[{{"kind":"balance","event_id":"B","at":"{AT}","qty":"1","qty":"2"}}]',
        ),
        ("json", []),
        ("json", FILL),
        ("json", [FILL, 1]),
        ("json", "[" * 5000),
        ("manual", [FILL]),
        ("manual", None),
    ],
)
def test_strict_envelopes_and_structure(fmt, data):
    with pytest.raises(ValueError):
        read(data, fmt)


def test_batch_requires_strict_scope_ids_and_bounded_content():
    values = SCOPE | {"format": "json", "content": json.dumps([FILL])}
    for change in (
        {"revision": "1"},
        {"plan": 0},
        {"expected_version": False},
        {"account": " "},
        {"venue": "../file"},
        {"owner": "other"},
        {"ingested_at": AT},
        {"format": "live"},
        {"content": " " * 262144 + "[]"},
    ):
        with pytest.raises(ValueError):
            Batch.model_validate(values | change)
    assert len(read([FILL] * 256)) == 256
    with pytest.raises(ValueError):
        read([FILL] * 257)
    with pytest.raises(ValueError):
        read("kind,event_id,at,qty\n" + f"balance,B1,{AT},1\n" * 257, "csv")
