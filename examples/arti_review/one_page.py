"""Reproduce the XPeng FY2025 revenue brief from the repository's SEC exhibit."""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from cagent_os.data_layer.lane2.extractor import EarningsReleaseExtractor

FIXTURE = ROOT / "tests/fixtures/edgar/xpev_6k_fy2025q4_earnings.html"
ACCESSION = "0001193125-26-117623"
SOURCE = "https://www.sec.gov/Archives/edgar/data/1810997/000119312526117623/d270013dex991.htm"

# Column order in this specific exhibit. Fail closed if the issuer's layout changes.
QUARTER_HEADERS = [
    ["Three Months Ended"],
    ["December 31,", "September 30,", "December 31,", "December 31,"],
    ["2024", "2025", "2025", "2025"],
    ["RMB", "RMB", "RMB", "US$"],
]
YEAR_HEADERS = [
    ["For the Year Ended December 31"],
    ["2024", "2025", "2025"],
    ["RMB", "RMB", "US$"],
]


def revenue_row(soup, headers):
    """Locate the detailed issuer statement and retain the source line for its revenue row."""
    matched = []
    for table in soup.find_all("table"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [" ".join(td.get_text(" ", strip=True).split()) for td in tr.find_all("td")]
            values = [v for v in cells if v]
            if values:
                rows.append((values, tr.sourceline))
        if [values for values, _ in rows[:len(headers)]] != headers:
            continue
        notes = [p.get_text(" ", strip=True) for p in table.find_all_previous("p", limit=4)]
        if "XPENG INC." not in notes or not any(note.startswith("(All amounts in thousands,") for note in notes):
            continue
        for values, line in rows:
            if values[0] == "Total revenues" and len(values) == len(headers[-1]) + 1:
                matched.append(([Decimal(x.replace(",", "")) * 1000 for x in values[1:]], line))
    if len(matched) != 1:
        raise ValueError("无法唯一定位带有期间、币种和千元单位的 Total revenues 明细行")
    return matched[0]


def verified_amount(records, kind, start, end, source_value):
    hits = [
        r for r in records
        if (r.period_type, r.period_start, r.period_end, r.currency, r.accession)
        == (kind, start, end, "CNY", ACCESSION)
        and r.metrics.get("revenue") == source_value
    ]
    if len(hits) != 1 or source_value <= 0:
        raise ValueError(f"{start} 至 {end}：缺少与财表明细金额一致的唯一人民币营收记录")
    return Decimal(str(hits[0].metrics["revenue"]))


def build_report(html, meta):
    expected = dict(ticker="XPEV", accession=ACCESSION, url=SOURCE,
                    form="6-K", filing_date="2026-03-20", document="d270013dex991.htm")
    if any(meta.get(key) != value for key, value in expected.items()):
        raise ValueError("附件身份与本次研究任务不符")
    records = EarningsReleaseExtractor().extract(html, meta).records
    soup = BeautifulSoup(html, "html.parser")
    quarter, q_line = revenue_row(soup, QUARTER_HEADERS)
    annual, y_line = revenue_row(soup, YEAR_HEADERS)
    q24 = verified_amount(records, "quarter", "2024-10-01", "2024-12-31", quarter[0])
    q25 = verified_amount(records, "quarter", "2025-10-01", "2025-12-31", quarter[2])
    fy24 = verified_amount(records, "fiscal_year", "2024-01-01", "2024-12-31", annual[0])
    fy25 = verified_amount(records, "fiscal_year", "2025-01-01", "2025-12-31", annual[1])
    q_growth = (q25 / q24 - 1) * 100
    fy_growth = (fy25 / fy24 - 1) * 100
    diff = q_growth - fy_growth
    relation = "低于" if diff < 0 else "高于" if diff > 0 else "等于"
    hundred_million = Decimal(100_000_000)
    return f"""# 小鹏汽车（XPEV）｜2025 年第四季度营收同比表现如何？

第四季度总营收为 **{q25/hundred_million:.2f} 亿元人民币**，同比变化 **{q_growth:+.1f}%**。季度增速{relation}全年增速，两者相差 **{abs(diff):.1f} 个百分点**。全年增速按整年营收计算，已包含第四季度。

| 比较口径 | 本期（人民币千元） | 上年同期（人民币千元） | 同比 |
| --- | ---: | ---: | ---: |
| 第四季度（各年 10/01 至 12/31） | {q25/1000:,.0f} | {q24/1000:,.0f} | {q_growth:+.1f}% |
| 全年（各年 01/01 至 12/31） | {fy25/1000:,.0f} | {fy24/1000:,.0f} | {fy_growth:+.1f}% |

本期为 2025 年，上年同期为 2024 年。同比按同币种明细金额相除后减一计算，百分点差使用舍入前的增速。

**证据**　小鹏于 {meta['filing_date']} 提交的 6-K 附件 EX-99.1，编号 {ACCESSION}。在未审计合并损益表查找 Total revenues 行。季度表读取第一、第三个 RMB 数值列，年度表读取前两个 RMB 数值列。原始 HTML 的季度行始于第 {q_line} 行，年度行始于第 {y_line} 行。[SEC 公告]({SOURCE}) · [本地原文](../../tests/fixtures/edgar/{FIXTURE.name})

**判断边界**　以上比较只衡量收入变化。判断增长来自销量、售价还是车型组合，还需要交付量、单车收入及产品结构的证据。该公告属于公司业绩发布稿，财表未经审计。
"""


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        metadata = json.loads(FIXTURE.with_suffix(".meta.json").read_text("utf-8"))
        print(build_report(FIXTURE.read_bytes(), metadata), end="")
    except (ValueError, OSError, ArithmeticError) as exc:
        sys.exit(f"无法生成报告：{exc}")
