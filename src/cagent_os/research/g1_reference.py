"""Selected official historical notices, independent of quotes and screening inputs."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

_NY = ZoneInfo("America/New_York")
_SP = (
    "https://press.spglobal.com/2024-09-06-Palantir-Technologies,-Dell-Technologies,"
    "-and-Erie-Indemnity-Set-to-Join-S-P-500-Others-to-Join-S-P-MidCap-400-and-S-P-SmallCap-600"
)
_NDX = "https://ir.nasdaq.com/news-releases/news-release-details/annual-changes-nasdaq-100-indexr-1"
_SEC = "https://www.sec.gov/Archives/edgar/data/"

# Dates are New York calendar days. The optional timestamp is SEC EDGAR's UTC
# acceptanceDateTime for the cited accession. The SPY event describes holdings
# as of the reporting date, not an acquisition or an index membership change.
_EVENTS = (
    (
        "ETF 持仓",
        "SPY 期末持有英伟达（NVDA）308,418,169 股",
        "2024-12-31",
        "2025-02-27",
        "美国证监会 · SPY 持仓披露",
        _SEC + "884394/000175272425043826/NPORT_J905_96606633_1224.htm",
        "2025-02-27T17:20:27Z",
    ),
    ("指数调入", "纳斯达克 100 纳入 PLTR", "2024-12-23", "2024-12-13", "纳斯达克", _NDX, None),
    ("指数调出", "纳斯达克 100 移出 SMCI", "2024-12-23", "2024-12-13", "纳斯达克", _NDX, None),
    ("指数调入", "标普 500 纳入 PLTR", "2024-09-23", "2024-09-06", "标普道琼斯指数", _SP, None),
    ("指数调出", "标普 500 移出 AAL", "2024-09-23", "2024-09-06", "标普道琼斯指数", _SP, None),
    (
        "退市",
        "PUCK 正式从纳斯达克退市，5 月 23 日已停牌",
        "2024-07-08",
        "2024-07-01",
        "美国证监会 · 公司 8-K",
        _SEC + "1836100/000149315224025806/form8-k.htm",
        "2024-07-01T20:30:39Z",
    ),
    (
        "拆股",
        "英伟达（NVDA）开始按 1 拆 10 调整后的价格交易",
        "2024-06-10",
        "2024-05-22",
        "英伟达投资者关系",
        (
            "https://investor.nvidia.com/news/press-release-details/2024/"
            "NVIDIA-Announces-Financial-Results-for-First-Quarter-Fiscal-2025/"
        ),
        None,
    ),
)


def snapshot(now: datetime) -> dict:
    """Report only changes both public and in effect by the requested cutoff."""
    if now.utcoffset() is None:
        raise ValueError("历史参考时点须带时区")
    now = now.astimezone(UTC)
    events = []
    for kind, title, effective, published, source, url, accepted in _EVENTS:
        # Date-only releases are considered available after the entire local
        # publication day. Use the opening bell as the effective-day boundary.
        available = (
            datetime.fromisoformat(accepted)
            if accepted
            else datetime.combine(date.fromisoformat(published) + timedelta(days=1), time.min, _NY)
        )
        opening = datetime.combine(date.fromisoformat(effective), time(9, 30), _NY)
        if now >= max(available, opening):
            events.append(
                {
                    "kind": kind,
                    "title": title,
                    "effective_on": effective,
                    "published_on": published,
                    "source": source,
                    "url": url,
                    "available_at": available.astimezone(UTC).isoformat(),
                }
            )
    return {
        "status": "仅列已披露且生效的历史样例，未覆盖全部变动。ETF 日期为持仓报告日。仅供核对，不参与筛选。",
        "as_of": now.isoformat(),
        "events": events,
    }
