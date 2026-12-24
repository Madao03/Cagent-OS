"""Offline exercise of the SEC subprocess contract and transport boundary."""

import io
import json
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256

import httpx
import pytest

from cagent_os.research import public_feed as feed

_SYMBOL = "NASDAQ:ORIG"
_STAMP = "2025-01-10T10:00:00+00:00"
_INDEX = "https://www.sec.gov/files/company_tickers_exchange.json"
_METADATA = "https://data.sec.gov/submissions/CIK0000000042.json"


def _accession(seq):
    return f"0000000042-25-{seq:06d}"


def _submission(seq, *, on=5, published=5, form="8-K", items="2.02,9.01"):
    return {
        "accessionNumber": _accession(seq),
        "form": form,
        "reportDate": f"2025-01-{on:02d}",
        "acceptanceDateTime": f"2025-01-{published:02d}T15:00:01.000Z",
        "items": items,
    }


def _folder(seq):
    return "/Archives/edgar/data/42/" + _accession(seq).replace("-", "") + "/"


def _index(seq):
    return f"https://www.sec.gov{_folder(seq)}{_accession(seq)}-index.htm"


def _exhibit(seq):
    return f"https://www.sec.gov{_folder(seq)}press-release.htm"


def _links(url):
    return f'<table><tr><td>2</td><td>Results</td><td><a href="{url}">doc</a></td><td>EX-99.1</td></tr></table>'.encode()


def _html(seq):
    return f"""<DOCUMENT>
<TYPE>EX-99.1
<FILENAME>press-release.htm
<TEXT>
<html><head><script>not visible</script></head><body>
<div>Quarterly revenue update from issuer, edition {seq}.</div>
<div>First <b>quarter</b> revenue was $2.1 million.</div>
<div hidden>not visible</div><span style="display: none">not visible</span>
<table><tr><td>Metric / GAAP</td><td>Amount</td></tr><tr><td>Revenue</td><td>2.1</td></tr></table>
<p>Our management will present a conference call with market commentary after the close, followed by questions from analysts.</p>
</body></html></TEXT></DOCUMENT>""".encode()


@pytest.fixture
def archive(monkeypatch):
    filings = [
        _submission(5, published=11),  # future
        _submission(4, published=9, items="12.02,5.31"),  # unrelated
        _submission(3, published=8, form="8-K/A"),
        _submission(2),
        _submission(1, on=1, published=1, form="10-Q"),
    ]
    issuer = {
        "cik": "0000000042",
        "tickers": ["ORIG"],
        "exchanges": ["Nasdaq"],
        "name": "Original Ltd",
        "filings": {
            "recent": {k: [f[k] for f in filings] for k in filings[0]},
            "files": [{}],
        },
    }
    data = {
        _INDEX: {
            "fields": ["cik", "name", "ticker", "exchange"],
            "data": [[42, "Original", "ORIG", "Nasdaq"]],
        },
        _METADATA: issuer,
    }
    for seq in (2, 3, 5):
        data[_index(seq)] = _links(_folder(seq) + "press-release.htm")
        data[_exhibit(seq)] = _html(seq)

    calls = []

    def read(_self, url):
        calls.append(url)
        reply = data[url]
        if isinstance(reply, feed.FeedError):
            raise reply
        return reply if isinstance(reply, bytes) else json.dumps(reply).encode()

    monkeypatch.setattr(feed._Session, "get", read)
    monkeypatch.setattr(feed, "_now", lambda: datetime.fromisoformat(_STAMP))
    return data, calls


def test_default_only_latest_and_skip_seen(archive):
    data, calls = archive
    first = feed.collect(_SYMBOL)
    (item,) = first["events"]
    assert not first["has_more"]
    assert item["symbol"] == _SYMBOL and item["url"] == _exhibit(3)
    assert item["occurred_at"] == "2025-01-05"
    assert item["published_at"] == "2025-01-08T15:00:01+00:00"
    assert item["received_at"] == first["checked_at"] == _STAMP
    assert item["raw_sha256"] == sha256(data[_exhibit(3)]).hexdigest()
    assert item["source"] == first["source"] == "SEC EDGAR"
    assert item["event_id"] == "sec:42:8-K:2.02:2025-01-05:99.1"
    assert _accession(3) in item["locator"]
    assert "not visible" not in item["text"]
    assert "First quarter revenue was $2.1 million." in item["text"].splitlines()
    assert "Revenue | 2.1" in item["text"].splitlines()
    assert calls == [_INDEX, _METADATA, _index(3), _exhibit(3)]
    again = feed.collect(_SYMBOL, first["cursor"])
    assert again["events"] == [] and again["cursor"] == first["cursor"]
    assert calls[4:] == [_INDEX, _METADATA]


def test_recover_stalled_page_and_keep_same_event_across_amendment(archive):
    data, _ = archive
    bounds = {"since": "2025-01-05", "until": "2025-01-08"}
    initial = feed.collect(_SYMBOL, **bounds)
    assert initial["has_more"] and initial["events"][0]["url"] == _exhibit(2)
    data[_exhibit(3)] = feed.FeedError("SEC 检查超时")
    with pytest.raises(feed.FeedError, match="超时"):
        feed.collect(_SYMBOL, initial["cursor"], **bounds)
    data[_exhibit(3)] = _html(3)
    recovered = feed.collect(_SYMBOL, initial["cursor"], **bounds)
    assert not recovered["has_more"]
    a, b = initial["events"][0], recovered["events"][0]
    assert a["event_id"] == b["event_id"]
    assert a["published_at"] < b["published_at"]
    assert a["raw_sha256"] != b["raw_sha256"]
    assert feed.collect(_SYMBOL, recovered["cursor"], **bounds)["events"] == []


def test_same_day_boundaries_and_late_posting(archive):
    data, _ = archive
    when = {"since": "2025-01-05T23:00:01+08:00", "until": "2025-01-05"}
    first = feed.collect(_SYMBOL, **when)
    assert first["events"][0]["url"] == _exhibit(2)
    assert not first["has_more"]
    for k, v in _submission(6).items():
        data[_METADATA]["filings"]["recent"][k].append(v)
    data[_index(6)] = _links(_folder(6) + "press-release.htm")
    data[_exhibit(6)] = _html(6)
    second = feed.collect(_SYMBOL, first["cursor"], **when)
    assert second["events"][0]["url"] == _exhibit(6)
    assert not second["has_more"]


def test_cursor_scope_and_coverage_gaps(archive):
    data, _ = archive
    initial = feed.collect(_SYMBOL)
    with pytest.raises(feed.FeedError, match="游标"):
        feed.collect(_SYMBOL, initial["cursor"], until="2025-01-05")
    with pytest.raises(feed.FeedError, match="分卷"):
        feed.collect(_SYMBOL, since="2024-12-01")
    with pytest.raises(feed.FeedError):
        feed.collect(_SYMBOL, since="2025-01-10T09:00:00")
    with pytest.raises(feed.FeedError):
        feed.collect(_SYMBOL, since="2025-01-09", until="2025-01-06")
    data[_METADATA]["filings"]["recent"]["items"][2] = "5.01"
    with pytest.raises(feed.FeedError, match="上次记录"):
        feed.collect(_SYMBOL, initial["cursor"])
    data[_METADATA]["filings"]["recent"]["items"].pop()
    with pytest.raises(feed.FeedError):
        feed.collect(_SYMBOL)


@pytest.mark.parametrize(
    "href",
    [
        "https://elsewhere.invalid/test.htm",
        _folder(2) + "press-release.htm",
        _folder(3) + "../escape.htm",
        _folder(3) + "%2e%2e/escape.htm",
        _folder(3) + "sample.htm?link",
        _folder(3) + "real.txt",
    ],
)
def test_never_follow_links_outside_exact_filing(archive, href):
    data, calls = archive
    data[_index(3)] = _links(href)
    with pytest.raises(feed.FeedError):
        feed.collect(_SYMBOL)
    assert calls == [_INDEX, _METADATA, _index(3)]


def test_identity_mismatch_or_bad_source_is_gap(archive):
    data, calls = archive
    with pytest.raises(feed.FeedError):
        feed.collect("NASDAQ:ORIG?owner=123")
    assert not calls
    with pytest.raises(feed.FeedError):
        feed.collect("NYSE:ORIG")
    data[_METADATA]["cik"] = "99"
    with pytest.raises(feed.FeedError, match="身份"):
        feed.collect(_SYMBOL)
    data[_METADATA]["cik"] = "42"
    data[_exhibit(3)] = b"<html>Forbidden</html>"
    with pytest.raises(feed.FeedError, match="正文"):
        feed.collect(_SYMBOL)
    data[_exhibit(3)] = _html(3).replace(
        b"<FILENAME>press-release.htm", b"<FILENAME>other.htm"
    )
    with pytest.raises(feed.FeedError, match="名称"):
        feed.collect(_SYMBOL)


@pytest.mark.parametrize(
    "status,expect", [(302, "302"), (429, "429"), (200, "大小限制"), (None, "超时")]
)
def test_transport_failures_and_no_redirect(monkeypatch, status, expect):
    @contextmanager
    def stream(method, url, **opts):
        assert method == "GET" and url == _INDEX
        assert opts["follow_redirects"] is False and opts["trust_env"] is False
        assert 0 < opts["timeout"] <= 10 and opts["headers"]["User-Agent"]
        if status is None:
            raise httpx.ReadTimeout("secret upstream text")
        yield httpx.Response(status, content=b"0" * 11)

    monkeypatch.setattr(feed.httpx, "stream", stream)
    monkeypatch.setattr(feed, "_MAX_BYTES", 10)
    with pytest.raises(feed.FeedError, match=expect) as err:
        feed.collect(_SYMBOL)
    assert "secret" not in str(err.value)


def test_cli_json_only_no_private_inputs(archive, monkeypatch, capsys):
    def cli(body):
        monkeypatch.setattr(
            feed.sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(body).encode()))
        )
        code = feed.main()
        return code, json.loads(capsys.readouterr().out)

    code, output = cli({"symbol": _SYMBOL, "owner": "PRIVATE"})
    assert code != 0 and set(output) == {"error"} and "PRIVATE" not in str(output)
    assert not archive[1]
    code, output = cli({"symbol": _SYMBOL})
    assert code == 0 and output["events"][0]["symbol"] == _SYMBOL
