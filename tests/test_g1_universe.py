"""Independent historical examples. Only synthetic local memberships and prices."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from cagent_os.research.g1_market import session
from cagent_os.research.g1_universe import Universe

MU, NVDA, AMD = "NASDAQ:MU", "NASDAQ:NVDA", "NASDAQ:AMD"
FRIDAY = datetime(2026, 12, 18, 22, tzinfo=UTC)
MONDAY = datetime(2026, 12, 21, 22, tzinfo=UTC)
EXAMPLE = {
    "version": 1,
    "name": "交叉成分演练",
    "snapshots": [
        {
            "effective_on": "2026-01-02",
            "available_at": "2026-01-02T20:00:00Z",
            "revision": 1,
            "members": [
                {"instrument": MU, "industry": "存储", "listed_on": "2021-01-04", "index": "组一"},
                {"instrument": MU, "industry": "存储", "listed_on": "2021-01-04", "index": "组二"},
                {
                    "instrument": NVDA,
                    "industry": "计算",
                    "listed_on": "2021-02-03",
                    "index": "组一",
                },
                {
                    "instrument": AMD,
                    "industry": "计算",
                    "listed_on": "2022-03-04",
                    "delisted_on": "2026-12-21",
                    "index": "组二",
                },
            ],
            "etfs": [
                {
                    "instrument": "NASDAQ:SOXX",
                    "effective_on": "2026-12-18",
                    "available_at": "2026-12-21T20:00:00Z",
                    "holdings": [
                        {"instrument": MU, "weight_pct": 25.75},
                        {"instrument": NVDA, "weight_pct": 74.25},
                    ],
                }
            ],
        }
    ],
}


def market(now):
    spans = []
    day = now.date()
    while len(spans) < 100:
        if span := session(MU, day):
            spans.append(span)
        day -= timedelta(days=1)
    result = {}
    for symbol in (MU, NVDA, AMD):
        bars = [
            {
                "opened_at": opened.isoformat(),
                "ends_at": end.isoformat(),
                "closed": True,
                "available_at": (end + timedelta(minutes=31)).isoformat(),
                "close": 100,
                "revision": 1,
            }
            for opened, end in reversed(spans)
        ]
        bars[-1]["close"] = {MU: 101, NVDA: 100, AMD: 99}[symbol]
        result[symbol] = {
            "instrument": symbol,
            "source": "offline sample",
            "currency": "USD",
            "status": "ok",
            "as_of": bars[-1]["ends_at"],
            "periods": {"1d": bars},
        }
    return result


@pytest.fixture
def sample(tmp_path):
    path = tmp_path / "sample_membership.json"
    path.write_text(json.dumps(EXAMPLE))
    return Universe(path)


def test_manifest_free_sample_does_not_claim_index_coverage(tmp_path):
    universe = Universe(tmp_path / "sample_membership.json")
    quotes = market(MONDAY)
    result = universe.snapshot(quotes, MONDAY)
    assert result["sample"] and result["complete"] and "三股样本" in result["universe"]
    assert "未接入指数成分" in result["status"]
    assert result["br100_pct"] == pytest.approx(100 / 3)
    assert not universe.path.exists()
    del quotes[AMD]
    partial = universe.snapshot(quotes, MONDAY)
    assert not partial["complete"] and partial["br100_pct"] is None
    assert partial["coverage"] == "2/3" and partial["above"] == 1


def test_historical_union_listing_and_fund_publication(sample):
    friday = sample.snapshot(market(FRIDAY), FRIDAY)
    assert friday["coverage"] == "3/3" and friday["above"] == 1
    assert not friday["industry_exposure"] and not friday["excluded"]
    assert next(m for m in friday["members"] if m["instrument"] == MU)["indices"] == [
        "组一",
        "组二",
    ]
    monday = sample.snapshot(market(MONDAY), MONDAY)
    assert monday["excluded"] == {AMD: "已退市"} and monday["coverage"] == "2/2"
    assert monday["br100_pct"] == 50 and monday["revision"] == 1
    assert monday["industry_exposure"]["NASDAQ:SOXX"]["industry_pct"] == {
        "存储": 25.75,
        "计算": 74.25,
    }


def test_only_visible_membership_revision_and_not_current_list(sample):
    doc = json.loads(sample.path.read_text())
    base = doc["snapshots"][0]
    doc["snapshots"].extend(
        [
            {
                **base,
                "revision": 2,
                "available_at": "2026-12-21T21:00:00Z",
                "members": base["members"][:1],
            },
            {**base, "effective_on": "2026-12-22", "members": base["members"][2:]},
        ]
    )
    sample.path.write_text(json.dumps(doc))
    assert sample.snapshot(market(FRIDAY), FRIDAY)["revision"] == 1
    result = sample.snapshot(market(MONDAY), MONDAY)
    assert result["revision"] == 2 and result["coverage"] == "1/1"
    assert result["br100_pct"] == 100 and not result["industry_exposure"]
    assert result["incomplete_etfs"] == ["NASDAQ:SOXX"]
    early = sample.snapshot({}, FRIDAY.replace(year=2025))
    assert early["br100_pct"] is None and not early["members"] and not early["complete"]


@pytest.mark.parametrize(
    "why", ["missing", "lookahead", "gap", "not_closed", "wrong_price", "stale"]
)
def test_incomplete_sample_withholds_ratio(sample, why):
    quotes = market(MONDAY)
    bars = quotes[MU]["periods"]["1d"]
    if why == "missing":
        bars.pop(0)
    elif why == "lookahead":
        bars[0]["available_at"] = (MONDAY + timedelta(seconds=1)).isoformat()
    elif why == "gap":
        bars[1] = bars[0]
    elif why == "not_closed":
        bars[90]["closed"] = False
    elif why == "wrong_price":
        bars[4]["close"] = float("nan")
    else:
        quotes[MU]["status"] = "stale"
    result = sample.snapshot(quotes, MONDAY)
    assert result["coverage"] == "1/2" and not result["complete"] and result["br100_pct"] is None


def test_recent_listing_does_not_borrow_prelisting_prices(sample):
    doc = json.loads(sample.path.read_text())
    doc["snapshots"][0]["members"][2]["listed_on"] = "2026-12-17"
    sample.path.write_text(json.dumps(doc))
    assert sample.snapshot(market(MONDAY), MONDAY)["coverage"] == "1/2"


def test_ambiguous_or_invalid_manifest_does_not_fall_back_to_current_members(sample):
    doc = json.loads(sample.path.read_text())
    doc["snapshots"][0]["members"][1]["industry"] = "冲突"
    for data in (json.dumps(doc), '{"bad":1}', "invalid"):
        sample.path.write_text(data)
        result = sample.snapshot(market(MONDAY), MONDAY)
        assert not result["complete"] and not result["members"] and result["br100_pct"] is None
        assert "未通过" in result["status"]


def test_symlink_is_not_followed(tmp_path, sample):
    alias = tmp_path / "alias.json"
    alias.symlink_to(sample.path)
    result = Universe(alias).snapshot(market(MONDAY), MONDAY)
    assert result["coverage"] == "0/0" and result["br100_pct"] is None
