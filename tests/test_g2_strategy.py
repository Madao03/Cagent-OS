"""P2b replay on generated OHLCV only. No live feeds, application data, or accounts."""

import json
from datetime import UTC, datetime, timedelta
from math import exp, sqrt
from statistics import stdev

import pytest
from pydantic import ValidationError

from cagent_os.research import g1_market as market
from cagent_os.research import g2_strategy as strategy
from cagent_os.research.g1_universe import Universe
from cagent_os.research.g2_strategy import P2bConfig, run_strategy
from cagent_os.research.g2_strategy_data import (
    AMD,
    MU,
    NVDA,
    SOXX,
    SPY,
    _synthetic_edition,
    _synthetic_quotes,
    calendar,
)
from cagent_os.research.g2_strategy_replay import Replay, _check, _expiry

NOW = datetime(2026, 12, 17, 22, tzinfo=UTC)
CONFIG = P2bConfig()


@pytest.fixture(scope="module")
def replay():
    return run_strategy(CONFIG, now=NOW)


def test_config_version_survives_roundtrip_and_has_no_unreviewed_fields():
    assert CONFIG.version == P2bConfig(**CONFIG.model_dump()).version
    assert CONFIG.version != P2bConfig(cost_bps=0).version
    for change in [
        {"fee": 2},
        {"min_listing_days": 20},
        {"liquidity_top": True},
        {"cost_bps": float("nan")},
        {"low_slots": 10},
        {"br_high_pct": 30},
        {"max_correlation": 1.01},
        {"etf": "OKX:BTC-USDT"},
        {"wait_days": 0},
    ]:
        with pytest.raises(ValidationError):
            P2bConfig(**change)
    for change in [
        {"sessions": 0},
        {"sessions": True},
        {"sessions": 121},
        {"source": "remote"},
    ]:
        with pytest.raises(ValueError):
            run_strategy(CONFIG, now=NOW, **change)


def test_demo_uses_point_in_time_membership_locked_ranks_and_lifecycle(replay):
    assert replay["sample"] and "合成" in replay["label"]
    assert json.loads(json.dumps(replay, allow_nan=False)) == replay
    assert replay == run_strategy(CONFIG, now=NOW + timedelta(days=10))
    days = replay["days"]
    assert len(days) == 40
    assert MU not in days[-6]["members"] and MU in days[-5]["members"]
    assert days[-5]["members"].count(NVDA) == 1
    assert days[-1]["br100_pct"] == 62.5
    assert days[-1]["coverage"] == "8/8"
    assert {"NYSE:DELAY", "NYSE:OLD", "NYSE:IPO"} <= {r["instrument"] for r in days[-1]["excluded"]}
    assert days[-1]["candidates"][0]["state"] == "triggered"
    signals = [r for day in days for r in day["signals"]]
    mu = [r for r in signals if r["instrument"] == MU]
    assert [r["state"] for r in mu] == [
        "locked",
        "watching",
        "watching",
        "watching",
        "triggered",
    ]
    assert [r["age"] for r in mu] == list(range(5))
    assert all(r["signal_date"] == "2026-12-11" and r["rank"] == 1 for r in mu)
    assert mu[-1]["expiry_date"] == "2026-12-28"
    assert mu[-1]["etf_exposure_pct"] == 3
    assert mu[-1]["weight_pct"] == pytest.approx(35 / 8 * 1.3)
    assert mu[-1]["total_exposure_pct"] == pytest.approx(35 / 8 * 1.3 + 3)
    assert all("满足" in text and "未" not in text for text in mu[-1]["reasons"])
    assert {"expired", "invalidated", "paused"} <= {r["state"] for r in signals}
    assert all(r["age"] == 10 for r in signals if r["state"] == "expired")
    for day in days:
        picks = day["candidates"]
        assert len({row["instrument"] for row in picks}) == len(picks)
        assert [r["rank"] for r in picks] == list(range(1, len(picks) + 1))
        if day["pause_left"]:
            assert day["slots"] <= 5
            assert not any(r["state"] in ("triggered", "locked") for r in day["signals"])


def test_portfolio_next_open_fees_drawdown_and_benchmark(replay):
    days = replay["days"]
    trades, summary = replay["trades"], replay["summary"]
    assert summary["trade_count"] == summary["closed_count"] == len(trades) == 2
    assert {t["instrument"] for t in trades} == {AMD, NVDA}
    assert not any(t["instrument"] == MU for t in trades)
    assert any(d["pause_left"] and len(d["positions"]) == 2 for d in days)
    dates = [d["date"] for d in days]
    net = 0
    for trade in trades:
        idx = dates.index(trade["trigger_date"])
        assert trade["entry_date"] == dates[idx + 1]
        assert trade["exit_date"] > trade["entry_date"] > trade["signal_date"]
        assert trade["cost"] == pytest.approx(
            (trade["entry_price"] + trade["exit_price"]) * trade["quantity"] / 1000
        )
        net += (trade["exit_price"] - trade["entry_price"]) * trade["quantity"] - trade["cost"]
        assert not any(p["instrument"] == trade["instrument"] for p in days[idx]["positions"])
        assert all(p["exit_date"] is None for p in days[idx + 1]["positions"])
    assert summary["cost"] == pytest.approx(sum(t["cost"] for t in trades))
    assert summary["return_pct"] == pytest.approx(100 * net / summary["initial_cash"])
    assert summary["benchmark_pct"] == pytest.approx(
        100 * (days[-1]["benchmark"] / days[0]["benchmark"] - 1)
    )
    nav = [d["equity"] for d in days]
    assert summary["max_drawdown_pct"] == pytest.approx(
        min(100 * (v / max(nav[: n + 1]) - 1) for n, v in enumerate(nav))
    )
    free = run_strategy(P2bConfig(cost_bps=0), now=NOW)
    assert free["summary"]["cost"] == 0
    assert free["summary"]["return_pct"] > summary["return_pct"]
    assert [t["trigger_date"] for t in free["trades"]] == [t["trigger_date"] for t in trades]


def test_factor_definitions_without_partial_periods():
    spans = calendar(NOW, 100)
    rows = [
        {"close": 100 * exp(0.002 * n), "revision": 1, "available_at": NOW.isoformat()}
        for n in range(100)
    ]
    factors = strategy._factors(rows, spans)
    assert factors["r2"] == pytest.approx(1)
    assert factors["clenow90"] == pytest.approx(100 * (exp(0.002 * 252) - 1))
    assert factors["efficiency60"] == pytest.approx(1)
    # Thursday's crash is not a completed weekly or monthly close.
    rows[-1]["close"] = 10
    after = strategy._factors(rows, spans)
    assert after["weekly_up"] and after["monthly_up"]
    returns = [rows[n]["close"] / rows[n - 1]["close"] - 1 for n in range(10, 100)]
    assert after["sharpe90"] == pytest.approx(sum(returns) / 90 * sqrt(252) / stdev(returns))


def test_v3_thresholds_friday_lock_and_holiday_count():
    info = {"br100_pct": 49, "pending": []}
    left = strategy._regime(info, [62, 60, 56, 55, 53], 0, CONFIG)
    assert (info["br_change_pp"], info["slots"], info["pause_left"], left) == (
        -13,
        5,
        5,
        4,
    )
    for breadth, slots in [(50, 8), (49.99, 5), (30, 5), (29.99, 2)]:
        info.update(br100_pct=breadth)
        strategy._regime(info, [breadth] * 5, 0, CONFIG)
        assert info["slots"] == slots
    assert _expiry(NOW.date(), 10) == "2027-01-04"
    signal = {"instrument": MU, "age": 10}
    rows = [{"open": 101, "low": 99}]
    metrics = {MU: {"close": 102, "sma20": 100, "sma100": 96}}
    info.update(br100_pct=30, excluded=[])
    assert _check(signal, info, metrics, rows, CONFIG)[0] == "triggered"
    info["pause_left"] = 1
    assert _check(signal, info, metrics, rows, CONFIG)[0] == "expired"
    signal["age"] = 9
    assert _check(signal, info, metrics, rows, CONFIG)[0] == "paused"
    info["pause_left"] = 0
    rows[0]["open"] = 102
    assert _check(signal, info, metrics, rows, CONFIG)[0] == "watching"
    rows[0].update(low=97, open=97)
    metrics[MU]["close"] = 98
    assert _check(signal, info, metrics, rows, CONFIG)[0] == "triggered"
    metrics[MU]["close"] = 97.99
    assert _check(signal, info, metrics, rows, CONFIG)[0] == "watching"
    metrics[MU]["close"] = 95
    assert _check(signal, info, metrics, rows, CONFIG)[0] == "invalidated"
    info["br100_pct"] = None
    info["br_change_pp"] = None
    assert _check(signal, info, {}, [], CONFIG)[0] == "pending"


def test_risk_rejection_correlation_industry_and_no_replacements():
    prices = _synthetic_quotes(calendar(NOW, 100))
    prices = {s: q["periods"]["1d"] for s, q in prices.items()}
    assert strategy._conflict(MU, {NVDA}, {MU: prices[MU], NVDA: prices[MU]}, 0.75)[0] == "excluded"
    assert strategy._conflict(MU, {NVDA}, {}, 0.75)[0] == "pending"
    replay = run_strategy(P2bConfig(industry_limit=1), now=NOW)
    friday = replay["days"][1]
    assert any("行业上限" in r["reasons"][0] for r in friday["excluded"])
    assert len([r for r in friday["signals"] if r["industry"] == "计算"]) == 1
    assert not any(t["instrument"] == AMD for t in replay["trades"])
    top = run_strategy(P2bConfig(liquidity_top=1), now=NOW)
    assert top["days"][-1]["coverage"] == "1/1"
    assert len([r for r in top["days"][-1]["excluded"] if "成交额" in r["reasons"][0]]) == 7


def test_open_order_missing_or_rebased_price_halts_without_repricing():
    for rows in (
        [],
        [{"close": 40}, {"open": 42, "close": 43}],
        [{"close": 80}, {"open": 82, "close": 83, "volume": 0}],
    ):
        replay = Replay(CONFIG)
        replay.last_closes = {MU: 80}
        replay.buys[MU] = {"budget": 1000}
        info = {"date": "2026-12-17", "pending": [], "br_change_pp": 0}
        replay.open_day(info, {MU: rows})
        assert replay.halted and info["pending"] and not replay.trades
        replay.close_day(dict(info, candidates=[], signals=[]), {MU: rows}, {})
        assert replay.warnings


@pytest.fixture
def archive(tmp_path, monkeypatch):
    def fail(*args):
        pytest.fail("strategy must not refresh the data source")

    monkeypatch.setattr(market, "_fetch", fail)
    db = market.Market(tmp_path / "market.db")
    yield db
    db.close()


def _load_archive(db, symbol, bars, observed):
    values = [
        (
            b["opened_at"],
            b["ends_at"],
            b["open"],
            b["high"],
            b["low"],
            b["close"],
            b["volume"],
        )
        for b in bars
    ]
    return db._record(symbol, market._stamp(observed), values, None, True, market.date(2020, 1, 1))


def test_daily_slice_matches_history_even_with_late_revisions_and_stale_checks(archive):
    bars = _synthetic_quotes(calendar(NOW, 110))[MU]["periods"]["1d"]
    assert _load_archive(archive, MU, bars, NOW) == len(bars)
    bars[-10]["volume"] += 1
    update = NOW + timedelta(hours=1)
    assert _load_archive(archive, MU, bars, update) == 1
    error = update + timedelta(hours=1)
    archive._record(MU, market._stamp(error), [], "模拟缺口", False, NOW.date())
    for cutoff in (NOW - timedelta(seconds=1), NOW, update, error):
        quote = archive.snapshot(cutoff)[MU]
        result = archive.daily_slice(cutoff, [MU], 20)[MU]
        for key in (
            "source",
            "as_of",
            "checked_at",
            "status",
            "currency",
            "instrument",
        ):
            assert result[key] == quote[key]
        assert result["periods"]["1d"] == quote["periods"]["1d"][-20:]
    with pytest.raises(ValueError):
        archive.daily_slice(NOW, [MU], -1)


def test_current_archive_must_never_be_used_as_historical_membership(tmp_path, archive):
    quotes = _synthetic_quotes(calendar(NOW, 140))
    for symbol in (MU, NVDA, AMD, SPY, SOXX):
        _load_archive(archive, symbol, quotes[symbol]["periods"]["1d"], NOW)
    sample = run_strategy(CONFIG, now=NOW, sessions=10, source="sample", market=archive)
    assert sample["summary"]["complete"] and "事后" in sample["label"]
    assert all(day["coverage"] == "3/3" for day in sample["days"])
    assert all(day["etf"]["reasons"] for day in sample["days"])
    path = tmp_path / "sample_membership.json"
    args = {
        "now": NOW,
        "sessions": 10,
        "source": "local",
        "market": archive,
        "universe": Universe(path),
    }
    missing = run_strategy(CONFIG, **args)
    assert all(d["pending"] and not d["members"] for d in missing["days"])
    assert not path.exists()
    path.write_text("invalid")
    assert not run_strategy(CONFIG, **args)["summary"]["complete"]
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "name": "样本",
                "snapshots": [
                    {
                        "effective_on": "2025-01-01",
                        "available_at": "2025-01-01T10:00:00Z",
                        "revision": 1,
                        "members": [
                            {
                                "instrument": MU,
                                "listed_on": "2021-01-04",
                                "industry": "存储",
                                "index": "S&P 500",
                            },
                        ],
                    }
                ],
            }
        )
    )
    strict = run_strategy(CONFIG, **args)
    assert all(day["br100_pct"] is None for day in strict["days"][:-1])
    assert strict["days"][-1]["br100_pct"] == 100
    assert strict["summary"]["return_pct"] is None and strict["summary"]["benchmark_pct"] is None
    assert not strict["trades"]


def test_one_breadth_drop_pauses_five_sessions_not_nine():
    history = [62] * 5
    remaining, seen = 0, []
    for _ in range(6):
        info = {"br100_pct": 49, "pending": []}
        remaining = strategy._regime(info, history, remaining, CONFIG)
        seen.append(info["pause_left"])
    assert seen == [5, 4, 3, 2, 1, 0]


@pytest.mark.parametrize("name", ["sample", "local"])
def test_no_archive_never_falls_back_to_demo(name):
    run = run_strategy(CONFIG, source=name, now=NOW, sessions=10)
    assert run["source"] == name and not run["trades"]
    assert run["summary"]["return_pct"] is None
    assert run["summary"]["benchmark_pct"] is None
    assert any("缺口" in warning for warning in run["warnings"])
    assert len(run["days"]) == 10
    for day in run["days"]:
        assert day["pending"] and day["br100_pct"] is None
        assert not day["candidates"] and not day["signals"]


class DailyArchive:
    def __init__(self):
        self.quotes = _synthetic_quotes(calendar(NOW, 145))

    def daily_slice(self, cutoff, symbols, count):
        result = {}
        for symbol in symbols:
            quote = self.quotes[symbol]
            visible = [
                b for b in quote["periods"]["1d"] if datetime.fromisoformat(b["ends_at"]) <= cutoff
            ][-count:]
            result[symbol] = dict(quote, as_of=visible[-1]["ends_at"], periods={"1d": visible})
        return result


def test_local_roll_freezes_previous_edition_cancels_deleted_member_and_waits_for_etf(
    tmp_path,
):
    path = tmp_path / "sample_membership.json"
    member = {
        "instrument": MU,
        "industry": "存储",
        "index": "SP500",
        "listed_on": "2018-01-03",
    }
    current = {
        "effective_on": "2026-01-02",
        "available_at": "2026-01-01T11:00:00Z",
        "revision": 1,
        "members": [member, dict(member, index="NDX")],
    }
    manifest = {"version": 1, "name": "核对时点", "snapshots": [current]}
    path.write_text(json.dumps(manifest))
    provider = DailyArchive()
    original = run_strategy(
        CONFIG,
        now=NOW,
        sessions=10,
        source="local",
        market=provider,
        universe=Universe(path),
    )
    assert original["days"][-1]["signals"][0]["state"] == "triggered"
    changed = dict(
        current,
        revision=2,
        available_at="2026-12-15T13:00:00Z",
        members=[dict(member, instrument=AMD)],
        etfs=[
            {
                "instrument": SOXX,
                "leveraged": False,
                "available_at": "2026-12-16T13:00:00Z",
                "holdings": [{"instrument": AMD, "weight_pct": 100}],
            }
        ],
    )
    manifest["snapshots"].extend(
        [
            changed,
            dict(changed, effective_on="2026-12-18", revision=3),
            dict(changed, revision=4, available_at="2026-12-17T22:00:01Z"),
        ]
    )
    path.write_text(json.dumps(manifest))
    revised = run_strategy(
        CONFIG,
        now=NOW,
        sessions=10,
        source="local",
        market=provider,
        universe=Universe(path),
    )
    assert revised["days"][:-3] == original["days"][:-3]
    day, publication, final = revised["days"][-3:]
    assert day["signals"][0]["instrument"] == MU
    assert day["signals"][0]["state"] == "invalidated"
    assert not day["exposure"] and day["etf"]["reasons"]
    assert publication["exposure"][SOXX]["industry_pct"] == {"存储": 100}
    assert all(d["revision"] == 2 and d["members"] == [AMD] for d in (day, publication, final))
    assert not revised["trades"]


@pytest.mark.parametrize(
    "issue", ["revision", "lookahead", "missing", "currency", "open", "short", "volume"]
)
def test_malformed_or_missing_archive_data_suppresses_incomplete_sample(issue):
    provider = DailyArchive()
    quote = provider.quotes[MU]
    rows = quote["periods"]["1d"]
    if issue == "revision":
        rows[-1]["revision"] = 0
    elif issue == "lookahead":
        rows[-1]["available_at"] = (NOW + timedelta(seconds=1)).isoformat()
    elif issue == "missing":
        rows.pop(-2)
    elif issue == "currency":
        quote["currency"] = "USDT"
    elif issue == "open":
        rows[-1]["closed"] = False
    elif issue == "short":
        del rows[:-99]
    else:
        rows[-1]["volume"] = float("nan")
    run = run_strategy(CONFIG, now=NOW, sessions=10, source="sample", market=provider)
    day = run["days"][-1]
    assert day["br100_pct"] is None and not day["candidates"]
    assert any(r["instrument"] == MU for r in day["pending"])
    assert run["summary"]["return_pct"] is None
    json.dumps(run, allow_nan=False)


@pytest.mark.parametrize("source", ["demo", "sample", "local"])
def test_daily_response_for_pool_card_timeline_and_missing_coverage(tmp_path, source):
    universe = Universe(tmp_path / "sample_membership.json")
    universe.path.write_text(
        json.dumps(
            {
                "version": 1,
                "name": "回放",
                "snapshots": [
                    {
                        "effective_on": "2025-01-02",
                        "available_at": "2025-01-02T15:00:00Z",
                        "revision": 1,
                        "members": [
                            {
                                "instrument": MU,
                                "industry": "存储",
                                "index": "SPX",
                                "listed_on": "2010-01-04",
                            }
                        ],
                    }
                ],
            }
        )
    )
    provider = DailyArchive()
    # A delayed receipt breaks the series without breaking the shape of the API.
    provider.quotes[MU]["periods"]["1d"][-3]["available_at"] = (NOW + timedelta(days=5)).isoformat()
    for archive in (provider, None):
        result = run_strategy(
            CONFIG, now=NOW, sessions=40, source=source, market=archive, universe=universe
        )
        assert isinstance(result["trades"], list)
        summary = result["summary"]
        assert summary["start"] and summary["end"] and summary["initial_cash"] > 0
        assert all(isinstance(m, str) for m in result["warnings"])
        for key in ("return_pct", "max_drawdown_pct", "benchmark_pct", "trade_count", "cost"):
            assert summary[key] is None or type(summary[key]) in (float, int)
        for d in result["days"]:
            assert all(
                isinstance(d[key], str)
                for key in ("date", "coverage", "universe", "as_of", "close_time")
            )
            assert type(d["slots"]) is int and type(d["pause_left"]) is int
            assert d["available_at"] is None or datetime.fromisoformat(d["available_at"]).tzinfo
            for key in ("br100_pct", "br_change_pp", "equity", "drawdown_pct", "benchmark"):
                assert d[key] is None or type(d[key]) in (int, float)
            assert d["members"] == [row["instrument"] for row in d["member_details"]]
            assert d["above"] == sum(m["above_sma100"] for m in d["member_details"])
            for row in d["member_details"]:
                assert row["industry"] and row["indices"]
                assert all(
                    type(row[key]) in (int, float)
                    for key in ("close", "sma100", "amount20", "liquidity_rank")
                )
            for row in d["signals"] + d["candidates"]:
                assert row["industry"] and row["groups"] and row["state"] and row["rank"] > 0
                if "signal_date" in row:
                    assert row["age"] >= 0
                for key in (
                    "close",
                    "sma20",
                    "sharpe90",
                    "clenow90",
                    "weight_pct",
                    "total_exposure_pct",
                ):
                    assert row[key] is None or type(row[key]) in (int, float)
            for r in d["signals"] + d["candidates"] + d["excluded"] + d["pending"] + [d["etf"]]:
                assert r["instrument"] and isinstance(r["reasons"], list)
                assert all(isinstance(text, str) for text in r["reasons"])
        if source != "demo":
            assert not result["summary"]["complete"] and result["summary"]["return_pct"] is None
            assert result["days"][-1]["pending"] and result["days"][-1]["equity"] is None
        json.dumps(result, allow_nan=False)


def test_wait_three_days_freezes_expiry_even_when_day_four_has_a_valid_pullback():
    replay = run_strategy(P2bConfig(wait_days=3), now=NOW)
    yesterday, today = replay["days"][-2:]
    assert any(r["instrument"] == MU and r["state"] == "expired" for r in yesterday["signals"])
    assert not any(r["instrument"] == MU for r in today["signals"])
    assert today["candidates"][0]["state"] == "ranked"
    assert len(replay["trades"]) == 1


def test_one_session_pause_is_not_restarted_by_the_same_five_day_decline():
    history = [60] * 6
    cfg = P2bConfig(pause_days=1)
    for expected in (1, 0, 0, 0, 0, 0):
        info = {"br100_pct": 48, "pending": []}
        assert strategy._regime(info, history, 0, cfg) == 0
        assert info["pause_left"] == expected


def test_etf_minimum_amount_leverage_and_unknown_weight_are_distinct():
    fund = _synthetic_edition(NOW.date()).etfs[0]
    prices = {
        SOXX: [{"close": 100, "volume": 200_000} for _ in range(61)],
        SPY: [{"close": 100}] * 61,
    }
    info = {"fund": fund, "pending": [], "excluded": []}
    assert strategy._etf(info, prices, CONFIG)[MU] == 3
    assert info["etf"]["relative_spy60_pct"] == 0
    assert info["etf"]["amount20"] == 20_000_000
    assert not info["pending"] and not info["excluded"]
    for leverage, target in [(True, "excluded"), (None, "pending")]:
        info = {
            "fund": fund.model_copy(update={"leveraged": leverage}),
            "pending": [],
            "excluded": [],
        }
        assert strategy._etf(info, prices, CONFIG) is None
        assert info[target][0]["instrument"] == SOXX
    prices[SOXX][-1]["volume"] -= 1
    info = {"fund": fund, "pending": [], "excluded": []}
    assert strategy._etf(info, prices, CONFIG) is None
    assert info["excluded"] and not info["pending"]


def test_confirmed_listing_date_does_not_require_extra_daily_prices(tmp_path):
    path = tmp_path / "sample_membership.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "name": "上市日独立核对",
                "snapshots": [
                    {
                        "effective_on": "2026-01-02",
                        "available_at": "2026-01-01T12:00:00Z",
                        "revision": 1,
                        "members": [
                            {
                                "instrument": MU,
                                "industry": "存储",
                                "index": "SPX",
                                "listed_on": "2015-01-02",
                            }
                        ],
                    }
                ],
            }
        )
    )
    cfg = P2bConfig(min_listing_days=250)
    provider = DailyArchive()
    local = run_strategy(
        cfg, source="local", sessions=10, now=NOW, market=provider, universe=Universe(path)
    )
    assert local["days"][-1]["coverage"] == "1/1" and local["summary"]["complete"]
    watchlist = run_strategy(cfg, source="sample", sessions=10, now=NOW, market=provider)
    assert watchlist["days"][-1]["coverage"] == "0/3"
    assert watchlist["summary"]["return_pct"] is None
