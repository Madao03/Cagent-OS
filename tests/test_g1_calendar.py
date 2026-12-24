import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cagent_os.research import g1_calendar as calendar
from cagent_os.research import g1_calendar_feed as feed
from cagent_os.research.g1_calendar import Calendar


def test_verified_revised_fomc_schedule_and_peer_earnings(tmp_path):
    path = tmp_path / "events.json"
    calendar = Calendar(path)
    now = datetime(2026, 12, 23, tzinfo=UTC)
    result = calendar.snapshot(now)
    events = result["events"]
    assert [e["date"] for e in events] == sorted(e["date"] for e in events)
    macro = [e for e in events if e["kind"] == "macro"]
    assert [e["date"] for e in macro] == [
        "2027-01-27",
        "2027-03-17",
        "2027-04-28",
        "2027-06-09",
        "2027-07-28",
        "2027-09-15",
        "2027-10-27",
        "2027-11-17",
        "2028-01-26",
    ]
    assert "策略会议" in macro[6]["title"] and "无利率决议" in macro[6]["title"]
    assert all(e["instrument"] is None and "暂定" in e["status"] for e in macro)
    assert all(e["url"].endswith("monetary20261112a.htm") for e in macro)
    earnings = [e for e in events if e["kind"] == "earnings"]
    assert [e["date"] for e in earnings] == ["2027-01-27", "2027-04-28", "2027-07-21"]
    assert all(e["instrument"] == "NASDAQ:ASML" for e in earnings)
    assert all(e["url"].startswith("https://investor.asml.com/") for e in earnings)
    assert "MU、NVDA、AMD" in result["status"] and "快照" in result["status"]
    assert datetime.fromisoformat(result["checked_at"]) < now
    assert calendar.refresh(now) == result
    assert not path.exists()


def test_local_event_dates_expiry_and_no_lookahead(tmp_path):
    calendar = Calendar(tmp_path / "unused.json")
    with pytest.raises(ValueError):
        calendar.snapshot(datetime(2027, 1, 1))
    assert calendar.snapshot(datetime(2026, 10, 1, tzinfo=UTC))["events"] == []
    # Thursday in Amsterdam but still Wednesday in New York.
    snap = calendar.refresh(datetime(2027, 1, 28, 1, tzinfo=UTC))
    assert [e["kind"] for e in snap["events"] if e["date"] == "2027-01-27"] == ["macro"]
    snap["events"][0]["url"] = "untrusted"
    assert calendar.snapshot(datetime(2027, 1, 28, 2, tzinfo=UTC))["events"][0]["url"].startswith(
        "https://www.federalreserve.gov/"
    )
    expired = calendar.refresh(datetime(2028, 1, 27, 6, tzinfo=UTC))
    assert expired["events"] == [] and "均已过" in expired["status"]
    assert expired["checked_at"] == snap["checked_at"]


NOW = datetime(2026, 12, 23, 22, tzinfo=UTC)
FIRST = {"MU": "2027-03-11", "NVDA": "unknown", "AMD": "tba"}


def fixture(ticker, day="Mar 11, 2027", corroboration="03/11/2027"):
    return {
        "status": {"rCode": 200},
        "data": {
            "heading": f"{ticker} Earnings Date",
            "announcement": f"Earnings announcement* for {ticker}: {day}",
            "reportText": f"Example is estimated to report earnings on  {corroboration}.",
        },
    }


def test_fixed_issuer_reader_refuses_conflicts_and_tba(monkeypatch):
    urls = set()

    def get(client, url):
        urls.add(url)
        assert not client.follow_redirects and not client.trust_env
        ticker = url.split("/")[-2]
        if ticker == "AMD":
            return fixture(ticker, "Feb 2, 2027", "TBA")
        if ticker == "NVDA":
            return fixture(ticker, "", "not available")
        return fixture(ticker)

    monkeypatch.setattr(feed, "_get", get)
    monkeypatch.setattr(feed, "_local_proxy", lambda: None)
    assert feed.collect() == FIRST
    assert urls == {
        f"https://api.nasdaq.com/api/analyst/{s}/earnings-date" for s in ("MU", "NVDA", "AMD")
    }
    with pytest.raises(ValueError):
        feed._check("OTHER")
    for data in (
        fixture("AMD"),
        fixture("MU", "Feb 30, 2027", "02/30/2027"),
        fixture("MU", corroboration="03/12/2027"),
        fixture("MU") | {"status": {"rCode": 400}},
    ):
        with pytest.raises(ValueError):
            feed._estimate("MU", data)


def test_refresh_is_nonpersonal_isolated_and_requires_opt_in(tmp_path, monkeypatch):
    calls = []

    def runner(args, **options):
        calls.append(args)
        assert len(args) == 3 and args[1] == "-IB"
        assert Path(args[2]).name == "g1_calendar_feed.py"
        assert options["cwd"] == options["env"]["HOME"] != str(tmp_path)
        assert not list(Path(options["cwd"]).iterdir())
        assert set(options["env"]) == {"HOME", "TMPDIR", "PATH", "PYTHON_DOTENV_DISABLED"}
        assert options["stdin"] == subprocess.DEVNULL and options["timeout"] == 12
        return subprocess.CompletedProcess(args, 0, json.dumps(FIRST).encode())

    monkeypatch.setattr(subprocess, "run", runner)
    path = tmp_path / "calendar.json"
    Calendar(path).refresh(NOW)
    assert not path.exists() and not calls
    result = Calendar(path, public=True).refresh(NOW)
    assert len(calls) == 1
    (mu,) = [e for e in result["events"] if e["instrument"] == "NASDAQ:MU"]
    assert "预估" in mu["status"] and mu["date"] == FIRST["MU"]
    assert mu["url"] == "https://www.nasdaq.com/market-activity/stocks/mu/earnings"
    assert "NVDA 未提供日期" in result["status"] and "AMD 待公布" in result["status"]
    assert Calendar(path).refresh(NOW) == result and len(calls) == 1


def test_visible_revisions_survive_restart_and_failures_cannot_resurrect_dates(
    tmp_path, monkeypatch
):
    day = timedelta(days=1)
    path = tmp_path / "calendar.json"
    service = Calendar(path, public=True)
    monkeypatch.setattr(calendar, "_fetch", lambda: FIRST)
    original = service.refresh(NOW)
    assert service.snapshot(NOW - day)["history"] == []
    assert service.refresh(NOW + day)["history"] == original["history"]
    later = FIRST | {"MU": "2027-03-17"}
    monkeypatch.setattr(calendar, "_fetch", lambda: later)
    changed = service.refresh(NOW + day * 2)
    assert len(changed["history"]) == 2
    assert "检查时间未前进" in service.refresh(NOW)["status"]
    restored = Calendar(path, public=True)
    assert restored.snapshot(NOW) == original
    assert restored.snapshot(NOW + day * 2) == changed

    def timeout():
        raise subprocess.TimeoutExpired("worker", 12)

    monkeypatch.setattr(calendar, "_fetch", timeout)
    failed = restored.refresh(NOW + day * 3)
    assert "MU 检查失败" in failed["status"]
    assert failed["history"][-2]["rows"] == later
    assert not any(e["instrument"] == "NASDAQ:MU" for e in failed["events"])
    assert Calendar(path).snapshot(NOW + day * 3) == failed
    monkeypatch.setattr(calendar, "_fetch", lambda: FIRST | {"MU": "tba"})
    latest = restored.refresh(NOW + day * 4)
    assert "MU 待公布" in latest["status"] and len(latest["history"]) == 4
    assert not any(e["instrument"] == "NASDAQ:MU" for e in latest["events"])


def test_cache_rejects_expired_dates_and_preserves_previous_file_on_write_failure(
    tmp_path, monkeypatch
):
    path = tmp_path / "calendar.json"
    service = Calendar(path, public=True)
    monkeypatch.setattr(calendar, "_fetch", lambda: FIRST)
    original = service.refresh(NOW)
    day = datetime(2027, 3, 11, 14, tzinfo=UTC)
    assert not any(e["instrument"] == "NASDAQ:MU" for e in service.snapshot(day)["events"])
    assert "MU 无后续日期" in service.snapshot(day)["status"]
    monkeypatch.setattr(calendar, "_fetch", lambda: FIRST | {"MU": "2027-03-19"})

    def fail(*args):
        raise OSError

    monkeypatch.setattr(calendar.os, "replace", fail)
    assert "保存失败" in service.refresh(day)["status"]
    assert list(tmp_path.iterdir()) == [path]
    assert Calendar(path).snapshot(NOW) == original


def test_malformed_cache_never_supplies_links_or_causes_overwrite(tmp_path, monkeypatch):
    monkeypatch.setattr(calendar, "_fetch", lambda: pytest.fail("invalid cache must stay intact"))
    unrelated = tmp_path / "unrelated"
    unrelated.write_text('{"schema":"other","url":"https://example.invalid"}')
    path = tmp_path / "calendar.json"
    path.symlink_to(unrelated)
    for file in (path, unrelated):
        result = Calendar(file, public=True).refresh(NOW)
        assert "缓存异常" in result["status"] and "example.invalid" not in str(result)
    assert path.is_symlink() and "example.invalid" in unrelated.read_text()
