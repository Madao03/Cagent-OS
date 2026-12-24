"""Exercise the local BTC fixtures against a disposable, owner-scoped workspace."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research import g4_demo, g4b_demo
from cagent_os.research.g1_portfolio import G1Portfolio
from cagent_os.research.g4_decisions import Decisions
from cagent_os.research.g4b_import import Batch
from cagent_os.research.g4b_ledger import Ledger
from cagent_os.research.store import Conflict, ResearchStore

END = datetime(2026, 12, 23, tzinfo=UTC)
NOW = END + timedelta(hours=12)
DAY = timedelta(days=1)
BTC = "OKX:BTC-USDT"
ETH = "OKX:ETH-USDT"
A, B = "demo-a", "demo-b"


@pytest.fixture
def lab(tmp_path):
    path = tmp_path / "lab"
    with ResearchStore.create(path, g4b_demo.IDENTITY) as store:
        g4b_demo.seed(store, clock=lambda: NOW)
    return path


def _book(store, owner, now=NOW):
    quotes = g4b_demo.ExerciseMarket().snapshot(now)
    return G1Portfolio(store).snapshot(owner, quotes, now=now)


def _plans(store, owner, now=NOW):
    decisions = Decisions(store, None, exercise=True)
    return decisions.read(owner, _book(store, owner, now), now)["items"]


def _read(store, plan, *, owner=A, at=NOW, known_at=NOW):
    return Ledger(store).read(owner, plan, 1, "paper", "OKX", at=at, known_at=known_at)


def test_exercise_identity_synthetic_market_and_separate_lots(lab):
    with pytest.raises(Conflict):
        ResearchStore.open(lab, g4_demo.IDENTITY)
    market = g4b_demo.ExerciseMarket(deadline=END)
    assert market.daily_slice(NOW, [BTC], 30) == {}
    for at, prices in ((END - 28 * DAY, (105, 50)), (END, (119, 55))):
        quotes = market.snapshot(at)
        assert (quotes[BTC]["price"], quotes[ETH]["price"]) == prices
        assert all(q["simulated"] for q in quotes.values())
        assert quotes[BTC]["adjustment"] == "归一化指数"
    with ResearchStore.open(lab, g4b_demo.IDENTITY) as store:
        assert not _plans(store, "unseeded")
        for owner in (A, B):
            rows = _book(store, owner)["positions"]
            lots = {p["lot"]: p for p in rows if p["instrument"] == BTC}
            assert {name: row["quantity"] for name, row in lots.items()} == {
                "底仓": "20",
                "后加仓": "10",
                "增量仓": "10",
                "晚到回报仓": "10",
            }
            assert [p["quantity"] for p in rows if p["is_cash"]] == ["1000"]
            plans = _plans(store, owner)
            assert [p["id"] for p in plans] == [1, 2, 3, 4]
            assert [p["lot_id"] for p in plans] == [
                lots["后加仓"]["lot_id"],
                lots["增量仓"]["lot_id"],
                None,
                lots["晚到回报仓"]["lot_id"],
            ]
            for index, plan in enumerate(plans, 5):
                assert plan["instrument"] == BTC
                assert plan["version"] == 2 and plan["revision"] == 1
                assert plan["initial"]["words"].startswith(f"BTC0{index}")
                for record in (plan["initial"], plan["active"]):
                    lot = record["frame"]["lot"]
                    if lot:
                        assert lot["lot_id"] == plan["lot_id"]
                        assert datetime.fromisoformat(
                            lot["as_of"]
                        ) < datetime.fromisoformat(record["at"])
            wait = plans[2]["active"]
            assert wait["frame"]["lot"] is wait["frame"]["benchmark_mark"] is None
            assert wait["frame"]["evaluation"]["mark"]["price"] == 105
            assert "未回踩，未成交" not in plans[2]["initial"]["words"]
            assert "期末 119" not in str(wait["terms"])
            assert plans[3]["active"]["frame"]["benchmark_mark"]["price"] == 50


def test_midnight_launch_leaves_time_to_receive_late_reports(tmp_path):
    now = END + timedelta(minutes=2)
    with ResearchStore.create(tmp_path / "midnight", g4b_demo.IDENTITY) as store:
        g4b_demo.seed(store, clock=lambda: now)
        wait = _plans(store, A, now)[2]["active"]
        assert wait["terms"]["horizon"] == (END - DAY).date().isoformat()
        assert datetime.fromisoformat(wait["at"]) == END - 29 * DAY
        assert (
            wait["terms"]["execution"]["expires_on"]
            == (END - 22 * DAY).date().isoformat()
        )
        assert _read(store, 4, at=now, known_at=now)["execution"]["reconciled"]


def test_btc05_timeout_and_owner_private_balance(lab):
    with ResearchStore.open(lab, g4b_demo.IDENTITY) as store:
        a, b = _read(store, 1), _read(store, 1, owner=B)
        assert [e["kind"] for e in a["events"]] == ["intent", "self_report", "timeout"]
        for view in (a, b):
            state = view["execution"]
            assert state["pending"] and not state["fills"]
            assert state["balance"] is None and state["position"] == "10"
            assert view["outcome"]["deviation"]["filled_qty"] is None
            assert not view["outcome"]["due"]
        balance = Batch(
            request_id="a-only",
            expected_version=a["version"],
            plan=1,
            revision=1,
            account="paper",
            venue="OKX",
            format="manual",
            content=json.dumps(
                {
                    "event_id": "A-B1",
                    "kind": "balance",
                    "at": NOW.isoformat(),
                    "qty": "7",
                }
            ),
        )
        Ledger(store).submit(A, balance, at=NOW)
        assert _read(store, 1)["execution"]["difference"] == "-3"
        assert _read(store, 1, owner=B) == b


def test_btc06_repeated_f1_and_cancel_survive_restart_without_book_changes(lab):
    with ResearchStore.open(lab, g4b_demo.IDENTITY) as store:
        book = _book(store, A)["positions"]
        initial = NOW - timedelta(minutes=33)
        repeated = NOW - timedelta(minutes=11)
        first = _read(store, 2, at=initial, known_at=initial)
        replay = _read(store, 2, at=repeated, known_at=repeated)
        assert first["execution"] == replay["execution"]
        assert first["execution"]["state"] == "partial"
        view = _read(store, 2)
        assert view["duplicates"] == 1
        assert _read(store, 2, owner=B)["execution"]["sold"] == "4"
        state = view["execution"]
        assert [e["event_id"] for e in state["fills"]] == ["F1"]
        assert state["sold"] == "4" and state["position"] == "6"
        (order,) = state["orders"]
        assert order["cancelled"] == "6" and order["remaining"] == "0"
        assert order["state"] == "cancelled"
        assert not view["outcome"]["due"]
    with ResearchStore.open(lab, g4b_demo.IDENTITY) as store:
        assert _read(store, 2) == view
        assert _book(store, A)["positions"] == book


def test_btc07_wait_expiry_and_empty_benchmark_keep_only_agreed_cash_result(lab):
    with ResearchStore.open(lab, g4b_demo.IDENTITY) as store:
        expires = END - 21 * DAY
        assert (
            _read(store, 3, at=expires - timedelta(seconds=1))["execution"]["state"]
            == "open"
        )
        assert _read(store, 3, at=expires)["execution"]["state"] == "expired"
        assert _read(store, 3, at=END, known_at=END)["outcome"]["end_price"] is None
        view = _read(store, 3)
        assert not view["execution"]["fills"]
        assert view["execution"]["orders"][0]["price"] == "100"
        result = view["outcome"]
        assert result["due"] and result["category"] == "unfilled"
        assert (
            result["capital"] == "1000"
            and result["cash_result"] == result["cash_pct"] == "0"
        )
        assert (result["low"], result["end_price"]) == ("102", "119")
        assert result["deviation"]["average_price"] is None
        assert (
            result["benchmark_start"]
            is result["actual_pct"]
            is result["opportunity_cost_pp"]
            is None
        )
        assert any("基准起点" in gap for gap in result["gaps"])


def test_btc08_late_fill_resolves_the_same_cutoff_without_rewriting_history(lab):
    received = END + timedelta(minutes=8)
    with ResearchStore.open(lab, g4b_demo.IDENTITY) as store:
        before = _read(store, 4, at=END, known_at=END)
        assert not before["execution"]["fills"]
        assert before["execution"]["difference"] == "-4"
        assert before["execution"]["state"] == "mismatch"
        assert before["outcome"]["actual_pct"] is None
        after = _read(store, 4, at=END, known_at=received)
        state = after["execution"]
        (fill,) = state["fills"]
        assert fill["event_id"] == "F8"
        assert datetime.fromisoformat(fill["at"]) == END - 2 * DAY
        assert datetime.fromisoformat(fill["ingested_at"]) == received
        assert state["reconciled"] and state["position"] == state["balance"] == "6"
        result = after["outcome"]
        assert not result["gaps"] and result["category"] == "executed"
        # 4 × 115 − 1 + 6 × (119 − 0.5) = 1170, versus 10 × 118.5.
        assert result["capital"] == "1050" and result["benchmark_pct"] == "9"
        assert float(result["actual_pct"]) == pytest.approx(100 * 120 / 1050)
        assert float(result["hold_pct"]) == pytest.approx(100 * 135 / 1050)
        assert _read(store, 4, at=END, known_at=END) == before
