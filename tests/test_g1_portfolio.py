"""Offline declarations and public-price fixtures. No account, provider or file reads."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research.g1_portfolio import G1Portfolio, PortfolioUpdate
from cagent_os.research.portfolio import Portfolio, Position
from cagent_os.research.store import Conflict, ResearchStore

NOW = datetime(2025, 5, 6, 22, tzinfo=UTC)
OPENED = (NOW - timedelta(days=3)).isoformat()
MU = {
    "instrument": "NASDAQ:MU",
    "quantity": "10",
    "currency": "USD",
    "cost_price": "80",
    "as_of": OPENED,
}
CASH = {"instrument": "CASH:USD", "quantity": "400", "currency": "USD", "as_of": OPENED}


def quote(symbol="NASDAQ:MU", price=104, previous=100, currency="USD"):
    return {
        "instrument": symbol,
        "source": "fixture",
        "currency": currency,
        "status": "ok",
        "price": price,
        "previous_close": previous,
        "as_of": NOW.isoformat(),
    }


MARKET = {
    "NASDAQ:MU": quote(),
    "NASDAQ:NVDA": quote("NASDAQ:NVDA", 145, 150),
    "OKX:BTC-USDT": quote("OKX:BTC-USDT", 60000, 58000, "USDT"),
}


def update(rows, version=0, key="initial", fmt="json"):
    return PortfolioUpdate(
        request_id=key,
        expected_version=version,
        format=fmt,
        content=rows if isinstance(rows, str) else json.dumps(rows),
    )


@pytest.fixture
def book(tmp_path):
    with ResearchStore.create(tmp_path / "lab", "training") as store:
        yield G1Portfolio(store)


def test_cost_cash_allocation_and_attribution_are_separate_by_currency(book):
    rows = [
        MU,
        CASH,
        {**MU, "instrument": "NASDAQ:NVDA", "quantity": 4, "cost_price": 130},
        {
            **MU,
            "instrument": "OKX:BTC-USDT",
            "currency": "USDT",
            "quantity": "0.002",
            "cost_price": "59000",
        },
    ]
    assert book.submit("a", update(rows)) == {"version": 4, "count": 4, "duplicate": False}
    snap = book.snapshot("a", MARKET, now=NOW)
    usd, usdt = snap["totals"]
    assert (usd["currency"], usd["market_value"], usd["cash"]) == ("USD", 2020, 400)
    assert (usd["cost_value"], usd["unrealized_pnl"]) == (1720, 300)
    assert usd["unrealized_pct"] == pytest.approx(30000 / 1720)
    assert usd["daily_pnl"] == 20 and usd["daily_pct"] == 1
    assert usdt["market_value"] == 120 and usdt["daily_pnl"] == 4
    assert usdt["currency"] == "USDT" and usdt["unrealized_pnl"] == 2
    positions = {p["instrument"]: p for p in snap["positions"]}
    mu = positions["NASDAQ:MU"]
    assert mu["weight_pct"] == pytest.approx(104000 / 2020)
    assert mu["unrealized_pnl"] == 240 and mu["unrealized_pct"] == 30
    assert mu["contribution_pct"] == 2 and mu["daily_pnl"] == 40
    assert positions["NASDAQ:NVDA"]["contribution_pct"] == -1
    assert positions["CASH:USD"]["is_cash"] and positions["CASH:USD"]["daily_pnl"] == 0
    assert positions["OKX:BTC-USDT"]["weight_pct"] == 100
    assert book.snapshot("b", MARKET, now=NOW)["history"] == []
    assert Portfolio(book.store).read("a")["positions"][0]["instrument"] == "CASH:USD"


def test_lot_identity_missing_basis_and_intraday_edits(book):
    book.submit("a", update([MU, CASH]))
    changed = {**MU, "as_of": (NOW - timedelta(hours=2)).isoformat(), "quantity": 9}
    del changed["cost_price"]
    book.submit("a", update(changed, 2, "edit", "manual"))
    snap = book.snapshot("a", MARKET, now=NOW)
    mu = next(p for p in snap["positions"] if not p["is_cash"])
    assert mu["lot_id"] == 1 and mu["market_value"] == 936
    assert mu["unrealized_pnl"] is mu["daily_pnl"] is mu["cost_price"] is None
    assert mu["weight_pct"] == pytest.approx(93600 / 1336)
    assert snap["totals"][0]["daily_pnl"] is snap["totals"][0]["cost_value"] is None
    book.submit("a", update({**changed, "cost_price": "90"}, 3, "fill-basis"))
    next_day = book.snapshot("a", MARKET, now=NOW + timedelta(days=1))
    assert next_day["totals"][0]["unrealized_pnl"] == 126
    assert next_day["totals"][0]["daily_pnl"] == 36
    close = {**changed, "quantity": "0", "as_of": (NOW - timedelta(hours=1)).isoformat()}
    book.submit("a", update(close, 4, "close"))
    snap = book.snapshot("a", MARKET, now=NOW)
    assert len(snap["positions"]) == 1 and snap["totals"][0]["daily_pnl"] is None
    book.submit("a", update({**changed, "as_of": NOW.isoformat()}, 5, "reopen"))
    mu = next(p for p in book.snapshot("a", MARKET, now=NOW)["positions"] if not p["is_cash"])
    assert mu["lot_id"] == 6 and mu["cost_price"] is None


def test_legacy_edits_and_same_lot_number_in_different_owner(book):
    book.submit("a", update(MU))
    book.submit("b", update({**MU, "cost_price": "70"}))
    legacy = Portfolio(book.store)
    for version, quantity in ((1, "15"), (2, "10")):
        legacy.submit(
            "a",
            Position(
                request_id=f"legacy-{version}",
                expected_version=version,
                action="position",
                instrument="NASDAQ:MU",
                label="MU",
                lot="main",
                quantity=quantity,
                currency="USD",
                as_of=NOW - timedelta(days=3 - version),
            ),
        )
    a = book.snapshot("a", MARKET, now=NOW)
    b = book.snapshot("b", MARKET, now=NOW)
    assert a["positions"][0]["cost_price"] is None
    assert b["positions"][0]["cost_price"] == 70
    assert a["positions"][0]["lot_id"] == b["positions"][0]["lot_id"] == 1
    assert b["history"][0]["totals"][0]["unrealized_pnl"] == 340


@pytest.mark.parametrize(
    "bad",
    [
        {"instrument": "NYSE:MU"},
        {"currency": "USDT"},
        {"status": "stale"},
        {"status": "error"},
        {"price": float("nan")},
        {"price": 0},
        {"price": -1},
        {"as_of": "bad"},
        {"as_of": (NOW + timedelta(seconds=1)).isoformat()},
        {"source": None},
    ],
)
def test_unavailable_exact_quote_suppresses_incomplete_numbers(book, bad):
    book.submit("a", update([MU, CASH]))
    snap = book.snapshot("a", {"NASDAQ:MU": quote() | bad}, now=NOW)
    usd = snap["totals"][0]
    assert not usd["complete"] and usd["cash"] == 400
    assert usd["market_value"] is usd["daily_pnl"] is usd["unrealized_pnl"] is None
    assert all(p["weight_pct"] is p["contribution_pct"] is None for p in snap["positions"])


def test_previous_close_missing_and_different_bitcoin_contract(book):
    book.submit("a", update([MU, {**MU, "instrument": "BTC/USD:spot", "currency": "USDT"}]))
    snap = book.snapshot("a", {**MARKET, "NASDAQ:MU": quote(previous=None)}, now=NOW)
    usd, usdt = snap["totals"]
    assert usd["complete"] and usd["market_value"] == 1040 and usd["daily_pct"] is None
    assert not usdt["complete"]
    book.submit("b", update({**MU, "instrument": "COINBASE:BTC-USD"}, fmt="manual"))
    market = {"COINBASE:BTC-USD": quote("COINBASE:BTC-USD", 120, 110)}
    assert book.snapshot("b", market, now=NOW)["totals"][0]["market_value"] == 1200


def test_csv_atomicity_and_shared_expected_version(book):
    csv = "\ufeffinstrument,quantity,currency,cost_price,lot,label,as_of\n"
    csv += f'NASDAQ:MU,10,USD,80,main,"模拟, MU",{OPENED}\n'
    with pytest.raises(ValueError):
        book.submit("a", update(csv + "X,-1,USD,4,lot,x,\n", fmt="csv"))
    assert Portfolio(book.store).read("a")["version"] == 0
    command = update(csv, fmt="csv")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: book.submit("a", command), range(2)))
    assert sorted(r["duplicate"] for r in results) == [False, True]
    assert book.snapshot("a", MARKET, now=NOW)["positions"][0]["label"] == "模拟, MU"
    with pytest.raises(Conflict):
        book.submit("a", update(MU, 1, "initial"))
    with pytest.raises(Conflict):
        book.submit("a", update(MU, 0, "stale"))
    with pytest.raises(Conflict):
        book.submit("a", update([CASH, {**MU, "quantity": 15}], 1, "bad-edit"))
    assert Portfolio(book.store).read("a")["version"] == 1


@pytest.mark.parametrize(
    ("fmt", "bad"),
    [
        ("json", [MU, MU]),
        ("json", {**MU, "owner": "b"}),
        ("manual", {**MU, "quantity": "-1"}),
        ("json", {**MU, "cost_price": "NaN"}),
        ("json", {**CASH, "currency": "HKD"}),
        ("json", {**CASH, "cost_price": 2}),
        ("csv", "instrument,quantity,quantity,currency\nX,1,2,USD"),
        ("csv", "instrument,quantity,currency,lot\nX,1,USD"),
        ("json", '{"instrument":"X","quantity":1,"quantity":2,"currency":"USD"}'),
        ("okx", {"code": "1", "data": []}),
        ("okx", {"data": [{"details": [{"ccy": "ETH", "cashBal": "1", "liab": "1"}]}]}),
        ("okx", {"data": [{"details": [{"ccy": "BTC", "spotBal": "1"}]}]}),
        (
            "usmart",
            {"holdInfos": [{"code": "MU", "exchangeType": 5, "moneyType": 2, "curHoldNum": 5}]},
        ),
        (
            "usmart",
            {"moneyType": 2, "multiAssetBusinessType": 21, "cashBalance": 5, "holdInfos": []},
        ),
        (
            "usmart",
            {
                "holdInfos": [
                    {"code": "MU", "exchangeType": 5, "curHoldNum": 1, "businessType": "SS"}
                ]
            },
        ),
        (
            "usmart",
            {"apiKey": "dummy", "holdInfos": [{"code": "MU", "exchangeType": 5, "curHoldNum": 5}]},
        ),
    ],
)
def test_invalid_files_do_not_write(book, fmt, bad):
    with pytest.raises(ValueError):
        book.submit("a", update(bad, fmt=fmt))
    assert book.snapshot("a", MARKET)["version"] == 0


def test_simulated_okx_uses_total_spot_cash_and_never_substitutes_usd_basis(book):
    sample = {
        "code": "0",
        "data": [
            {
                "uTime": str(int(NOW.timestamp() * 1000)),
                "details": [
                    {"ccy": "BTC", "cashBal": "0.002", "spotBal": "1", "openAvgPx": "55000"},
                    {"ccy": "USDT", "cashBal": "100"},
                ],
            }
        ],
    }
    book.submit("a", update(sample, fmt="okx"))
    snap = book.snapshot("a", MARKET)
    assert snap["totals"][0]["market_value"] == 220
    assert snap["totals"][0]["unrealized_pnl"] is None
    assert snap["totals"][0]["daily_pnl"] == 4
    assert {p["lot"] for p in snap["positions"]} == {"OKX"}
    assert {p["as_of"] for p in snap["positions"]} == {NOW.isoformat()}


def test_simulated_usmart_uses_stock_quantities_and_own_public_prices(book):
    sample = {
        "code": 0,
        "data": {
            "assetSingleInfoRespVOS": [
                {
                    "multiAssetBusinessType": 21,
                    "moneyType": 1,
                    "cashBalance": "200",
                    "holdInfos": [
                        {
                            "code": "MU",
                            "exchangeType": 5,
                            "curHoldNum": "12",
                            "costPrice": "88",
                            "marketValue": 111111,
                            "todayProfitDB": -1111,
                        },
                    ],
                },
                {
                    "multiAssetBusinessType": 11,
                    "moneyType": 2,
                    "holdInfos": [
                        {
                            "code": "00700",
                            "exchangeType": 0,
                            "curHoldNum": "100",
                            "costPrice": "300",
                        },
                    ],
                },
            ]
        },
    }
    book.submit("a", update(sample, fmt="usmart"))
    snap = book.snapshot("a", MARKET)
    assert {p["instrument"] for p in snap["positions"]} == {"CASH:USD", "NASDAQ:MU", "HKEX:00700"}
    hkd, usd = snap["totals"]
    assert hkd["cost_value"] == 30000 and hkd["market_value"] is None
    assert usd["market_value"] == 1448 and usd["daily_pnl"] == 48
    assert usd["unrealized_pnl"] == 192


def test_background_refresh_persists_one_mark_per_utc_day_across_restart(tmp_path):
    directory = tmp_path / "lab"
    with ResearchStore.create(directory, "training") as store:
        book = G1Portfolio(store)
        book.submit("a", update(MU))
        book.submit("b", update(CASH))
        book.refresh_all(MARKET, now=NOW)
        book.refresh_all({"NASDAQ:MU": quote(price=102)}, now=NOW + timedelta(minutes=1))
    with ResearchStore.open(directory, "training") as store:
        book = G1Portfolio(store)
        tomorrow = NOW + timedelta(days=1)
        a = book.snapshot("a", MARKET, now=tomorrow)
        b = book.snapshot("b", MARKET, now=tomorrow)
        assert [r["totals"][0]["market_value"] for r in a["history"]] == [1020, 1040]
        assert [r["totals"][0]["market_value"] for r in b["history"]] == [400, 400]
        assert a["version"] == b["version"] == 1


def test_temporary_outage_keeps_prior_mark_but_current_values_stay_unknown(book):
    book.submit("a", update(MU))
    book.refresh_all(MARKET, now=NOW)
    outage = book.snapshot("a", {}, now=NOW + timedelta(minutes=2))
    assert outage["totals"][0]["market_value"] is None
    assert outage["history"][0]["as_of"] == NOW.isoformat()
    assert outage["history"][0]["totals"][0]["market_value"] == 1040
    book.submit("a", update(CASH, 1, "add-cash"))
    changed = book.snapshot("a", {}, now=NOW + timedelta(minutes=3))
    assert changed["history"][0]["totals"][0]["market_value"] is None
    assert changed["history"][0]["totals"][0]["cash"] == 400
