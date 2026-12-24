"""Offline boundaries on the reviewed, partial reference timeline."""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import pytest

from cagent_os.research.g1_reference import snapshot


@pytest.mark.parametrize(
    ("at", "kinds"),
    [
        ("2024-06-10T13:30:00Z", ["拆股"]),
        ("2024-07-08T13:30:00Z", ["退市"]),
        ("2024-09-23T13:30:00Z", ["指数调入", "指数调出"]),
        ("2024-12-23T14:30:00Z", ["指数调入", "指数调出"]),
        ("2025-02-27T17:20:27Z", ["ETF 持仓"]),
    ],
)
def test_require_publication_and_effective_date(at, kinds):
    moment = datetime.fromisoformat(at)
    before = snapshot(moment - timedelta(microseconds=1))["events"]
    current = snapshot(moment)["events"]
    assert [event["kind"] for event in current if event not in before] == kinds
    assert all(datetime.fromisoformat(event["available_at"]) <= moment for event in current)


def test_reference_is_labeled_partial_and_never_backdates_fund_disclosure():
    before = snapshot(datetime(2025, 1, 1, tzinfo=UTC))
    assert all("SPY" not in row["title"] for row in before["events"])
    result = snapshot(datetime.fromisoformat("2025-02-28T01:20:27+08:00"))
    assert result["as_of"] == "2025-02-27T17:20:27+00:00"
    assert "样例" in result["status"] and "不参与筛选" in result["status"]
    assert len(result["events"]) == 7
    spy = result["events"][0]
    assert spy["published_on"] == "2025-02-27" and spy["effective_on"] == "2024-12-31"
    for row in result["events"]:
        url = urlsplit(row["url"])
        assert url.scheme == "https" and url.hostname in {
            "ir.nasdaq.com",
            "press.spglobal.com",
            "www.sec.gov",
            "investor.nvidia.com",
        }
    with pytest.raises(ValueError):
        snapshot(datetime(2025, 1, 1))
