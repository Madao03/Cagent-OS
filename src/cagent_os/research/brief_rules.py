"""Deterministic retrieval for the morning brief, not a model verdict.

The collector binds the issuer. Plans can select a matching line, but cannot
supply missing source fields. A review is an invitation to read evidence.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from decimal import Context, Decimal, localcontext


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _time(value) -> datetime | None:
    try:
        t = datetime.fromisoformat(value) if isinstance(value, str) else value
        if isinstance(t, datetime) and t.utcoffset() is not None:
            return t.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    return None


def _result(route, code, reason, source=None, **extra) -> dict:
    line, quote = source or (None, "")
    return {
        "route": route,
        "code": code,
        "reason": reason,
        "quote": quote,
        "line": line,
        "value": None,
        "low": None,
        "high": None,
        "fiscal_quarter": None,
        "formula": None,
        **extra,
    }


def _gap(source, code, reason) -> dict:
    return _result("gap", code, reason, source)


def _unrelated(reason="原文没有匹配本条计划的事实。") -> dict:
    return _result("unrelated", "not_relevant", reason)


def _passages(raw: str):
    """Prefer full source lines, otherwise preserve verbatim sentence boundaries."""
    if len(raw) <= 500:
        return (raw,)
    return re.split(r"(?<=[。！？!?])|(?<=\.)\s+", raw)


def _timing(doc, plan, source):
    public = _time(doc.get("published_at"))
    if public is None:
        return _gap(
            source, "missing_time", "缺少带时区的公开时间，不能确定当时是否已知。"
        )
    latest = public
    for name in ("fetched_at", "received_at", "available_at"):
        if doc.get(name) is None:
            continue
        t = _time(doc[name])
        if t is None or t < public or (name == "available_at" and t < latest):
            return _gap(source, "invalid_time", "公开、收到和可用时间不一致，请核对。")
        latest = max(latest, t)
    if "as_of" in doc:
        cutoff = _time(doc["as_of"])
        if cutoff is None or latest > cutoff:
            return _gap(None, "not_visible", "该版本在指定时点尚不可用。")
    confirmed = _time(plan.get("confirmed_at"))
    bound = _time(plan["bound_at"]) if "bound_at" in plan else confirmed
    if (
        not str(plan.get("thesis") or "").strip()
        or confirmed is None
        or confirmed >= public
        or bound is None
        or bound >= public
    ):
        return _gap(
            source,
            "missing_baseline",
            "缺少公告公开前已确认的判断基线，不能事后补作事前预期。",
        )
    return None


# Accept only unambiguous self-contained guidance. Never infer the issuer's
# fiscal year from publication date or join a percentage to another row.
_MARGIN = re.compile(r"毛利率|gross[ -]+margin\b", re.ASCII)
_BASIS = r"(?:非|\bnon)[ \-‐‑–]*gaap\b"
_GUIDE = re.compile(r"指引|业绩展望|\b(?:guidance|outlook)\b", re.ASCII)
_QUARTER = re.compile(
    r"\bfy\s*(\d{4})[ /-]*q([1-4])\b|\bq([1-4])[ /-]*fy\s*(\d{4})\b|"
    r"\bfiscal q([1-4]) (\d{4})\b|"
    r"\b(first|second|third|fourth)[ -]quarter of fiscal (?:year )?(\d{4})\b|"
    r"(\d{4})财年(?:第)?([一二三四1234])季度",
    re.ASCII,
)
_NUMBER = r"[+\-−]?\d{1,4}(?:\.\d{1,12})?"
_RANGE = re.compile(
    rf"(?<![.\d+−-])({_NUMBER})\s*%\s*(?:[-–—~至到]|to)\s*({_NUMBER})\s*%",
    re.ASCII,
)
_WRONG = re.compile(
    r"实绩|实际|已实现|市场预期|券商|一致预期|分析师|传闻|传言|未知|未披露|撤回|待核|不再|并非|缺失|待补|"
    r"\b(?:actuals?|reported|achieved|consensus|analysts?|estimates?|withdrawn|rumou?red|not|no)\b|"
    r"收入|营收|净利率|每股收益|营业利润率|税率|增长率|\b(?:revenue|eps|tax rate|net margin|growth)\b|\?",
    re.ASCII,
)
_WITHDRAWAL = re.compile(
    r"撤回|撤销|作废|不再有效|不再适用|废止|取消指引|失效|"
    r"\b(?:withdraw(?:s|n|ing|al)?|withdrew|rescind(?:s|ed|ing)?|retract(?:s|ed|ion)?|"
    r"cancel(?:s|l?ed|l?ation)?|revok(?:ed|ing|es?)|revocation|"
    r"superseded|no longer (?:valid|applicable)|(?:not|no longer) (?:be )?rel(?:y|ied) (?:up)?on)\b",
    re.ASCII,
)
_SUSPENDED = re.compile(
    r"暂停|暂缓|中止|原指引仅供参考|历史指引|"
    r"\b(?:suspend(?:s|ed|ing)?|suspension|on hold|previously published ranges?|historical guidance)\b",
    re.ASCII,
)
_REVOCATION_DOUBT = re.compile(
    r"未|不|没|并非|否认|辟谣|不会|无意|传闻|尚无|并无|可能|考虑|计划|拟|将|若|假如|如果|是否|\?|"
    r"\b(?:not|never|no|den(?:y|ies|ied)|rumou?rs?|false|untrue|may|might|can|could|"
    r"would|will|if|unless|potential(?:ly)?|consider(?:s|ed|ing)?)\b|n['’]t\b",
    re.ASCII,
)


def _periods(text: str) -> list[str]:
    periods = []
    for year, q, other_q, other_y, fq, fy, ordinal, y, cn_y, cn_q in _QUARTER.findall(
        text
    ):
        if ordinal:
            q = ("first", "second", "third", "fourth").index(ordinal) + 1
        if cn_q:
            q = cn_q if cn_q.isdigit() else "一二三四".index(cn_q) + 1
        periods.append(f"FY{year or other_y or fy or y or cn_y}Q{q or other_q or fq}")
    return periods


def _quarter(text: str) -> str | None:
    matches = _periods(text)
    if (
        len(matches) != 1
        or len(re.findall(r"\bq[1-4]\b|(?<=\d)q[1-4]\b", text, re.ASCII)) != 1
    ):
        return None
    return matches[0]


def _withdrawal(text, fiscal):
    revoked = _WITHDRAWAL.search(text)
    if revoked or _SUSPENDED.search(text):
        periods = set(_periods(text))
        if periods and fiscal not in periods:
            return None
        # A vague warning warrants a gap, but cannot end a prior dated wait.
        if (
            revoked
            and len(periods) <= 1
            and (_GUIDE.search(text) or _MARGIN.search(text))
            # Strip the revocation phrase first: "no longer valid" is
            # affirmative, but "has not been withdrawn" is not.
            and not _REVOCATION_DOUBT.search(_WITHDRAWAL.sub("", text))
        ):
            return "withdrawn"
        return "withdrawal_uncertain"
    return None


def _format(number: Decimal) -> str:
    value = format(number, "f")
    return value.rstrip("0").rstrip(".") if "." in value else value


def _guidance(rows, plan) -> dict:
    fiscal = str(plan.get("fiscal_quarter") or "").strip().upper()
    threshold = str(plan.get("threshold") if plan.get("threshold") is not None else "")
    if not re.fullmatch(r"FY\d{4}Q[1-4]", fiscal) or not re.fullmatch(
        _NUMBER, threshold, re.ASCII
    ):
        return _gap(rows[0], "missing_baseline", "缺少事前财季或复核下限，不能比较。")
    limit = Decimal(threshold.replace("−", "-"))
    if limit > 100:
        return _gap(rows[0], "invalid_threshold", "个人毛利率复核下限超出可用范围。")
    accepted = []
    for row in rows:
        line = _fold(row[1])
        if _quarter(line) != fiscal:
            continue
        if _WRONG.search(line) or not _GUIDE.search(line):
            continue
        # Do not borrow an unrelated range even when a flattened table
        # contains the right quarter and basis somewhere on the same line.
        if re.search(r"[。!?;]|\.\s+", line.rstrip("。. ")):
            continue
        if not re.search(_BASIS, line, re.ASCII) or line.count("gaap") != 1:
            continue
        found = _RANGE.search(line)
        if not found or line.count("%") != 2 or len(_MARGIN.findall(line)) != 1:
            continue
        # A different metric could follow the margin mention in one clause.
        # Permit only a short connector between the identified metric and range.
        prefix = line[: found.start()]
        fields = [
            _MARGIN.search(prefix),
            _GUIDE.search(prefix),
            re.search(_BASIS, prefix, re.ASCII),
        ]
        if not all(fields):
            continue
        connector = prefix[max(m.end() for m in fields) :]
        if not re.fullmatch(
            r"[\s:()|,]*(?:(?:约?为|区间|在|is|of|between|range|from|to be)\s*){0,3}",
            connector,
        ):
            continue
        low, high = (Decimal(v.replace("−", "-")) for v in found.groups())
        if low > high or high > 100:
            return _gap(
                row, "invalid_range", "原文区间倒置或超出毛利率范围，不能比较。"
            )
        accepted.append((low, high, row))
    if not accepted:
        return _gap(
            rows[0],
            "wrong_scope",
            "缺少同一财季、同一行明确披露的非 GAAP 毛利率指引上下限，实绩或其他口径不能代替。",
        )
    if len({(lo, hi) for lo, hi, _ in accepted}) > 1:
        return _gap(
            accepted[0][2],
            "conflicting_ranges",
            "同季出现多组不同指引，须核对原件版本。",
        )
    low, high, row = accepted[0]
    with localcontext(Context(prec=40)):
        midpoint = (low + high) / 2
    hit = midpoint < limit
    return _result(
        "review" if hit else "quiet",
        "triggered" if hit else "not_triggered",
        f"{fiscal} 非 GAAP 毛利率指引中点 {_format(midpoint)}%，"
        f"{'低于' if hit else '未低于'}本人复核线 {_format(limit)}%。",
        row,
        low=_format(low),
        high=_format(high),
        value=_format(midpoint),
        formula="(low + high) / 2",
        fiscal_quarter=fiscal,
    )


_REVENUE = re.compile(r"^\s*(?:[•*\-]\s*)?(?:total\s+)?revenues?\b", re.ASCII)
_AMOUNT = r"(?:us\s*\$|\$|usd\s+)\s*((?:\d{1,3}(?:,\d{3}){1,5}|\d{1,18})(?:\.\d{1,12})?)\s+(thousand|million|billion|trillion)"
_PAIR = re.compile(
    r"\s*(?:(?:of|was|were|totaled|totalled)\s+|:\s*)?"
    + _AMOUNT
    + r",?\s+(?:versus|vs\.?|compared (?:to|with))\s+"
    + _AMOUNT
    + r"\s+(?:(?:for|in)\s+)?(?:the\s+)?(?:prior|previous|preceding)\s+quarter\b",
    re.ASCII,
)
_YEAR_AGO = re.compile(
    r"\s+and " + _AMOUNT + r" for the same (?:period|quarter) last year\.?", re.ASCII
)
_SEGMENT = re.compile(
    r"\b(?:segments?|units?|divisions?|subsidiar(?:y|ies)|regions?|products?)\b|分部|事业部|业务单元|子公司",
    re.ASCII,
)
_OTHER_SCOPE = re.compile(
    r"\b(?:guidance|outlook|estimate[ds]?|forecast|pro forma|segment|expected|adjusted|non[- ]gaap|withdrawn|incorrect|pending|subject to confirmation|misstatement|retracted|unauthorized)\b",
    re.ASCII,
)


def _heading(lines, number):
    """Require an adjacent fiscal heading. Do not hop over an unknown subheading."""
    found = None
    for i in range(number - 2, max(-1, number - 32), -1):
        raw = lines[i]
        line = _fold(raw.strip())
        if not line:
            continue
        if (head := _REVENUE.match(line)) and _PAIR.match(line, head.end()):
            # All comparable pairs under the same heading must agree.
            continue
        if _SEGMENT.search(line):
            return None
        if _OTHER_SCOPE.search(line):
            break
        periods = _periods(line)
        if not found:
            # Even a dated section such as "FY2025Q1 Cloud Results" can
            # describe a division. Only accept issuer-wide result headings.
            label = _QUARTER.sub("", line).strip(" :.-")
            if len(periods) != 1 or not re.fullmatch(
                r"(?:(?:consolidated |financial )?(?:results|highlights))?", label
            ):
                return None
            found = (periods[0], i + 1, raw)
        elif any(period != found[0] for period in periods):
            return None
    return found


def _prior(quarter):
    year, q = int(quarter[2:6]), int(quarter[-1])
    return f"FY{year - 1:04}Q4" if q == 1 else f"FY{year:04}Q{q - 1}"


def _comparison_tail(tail, quarter):
    """Unrecognized qualifiers can change the entity, basis or periods."""
    tail = tail.rstrip(". \t")
    if not tail or _YEAR_AGO.fullmatch(tail):
        return True
    if not re.fullmatch(
        r"\s*\(\s*period\s+vs\.?\s+period\s*\)", _QUARTER.sub("period", tail)
    ):
        return False
    return _periods(tail) == [quarter, _prior(quarter)]


_USD_MILLIONS = re.compile(r"\$\s*(\d{1,3}(?:,\d{3}){1,5}|\d{1,18})", re.ASCII)


def _reported_pairs(lines, rows, quarter):
    """Only use first GAAP columns with explicit units and named fiscal periods.

    Never infer a company's fiscal calendar from its filing date. The short
    years below must match the four-digit highlights period and its predecessor.
    """
    for number, quote in rows:
        if number < 4 or "|" not in quote:
            continue
        title, units, periods = (
            _fold(s.strip()) for s in lines[number - 4 : number - 1]
        )
        if title not in {
            "quarterly financial results",
            "consolidated statements of operations",
        }:
            continue
        if number > 4 and _SEGMENT.search(_fold(lines[number - 5])):
            continue
        if not re.fullmatch(
            r"\(?in millions(?:, except per share amounts)?\)?"
            r"(?:\s*\|\s*gaap(?: \(\d+\))?(?:\s*\|\s*non-gaap(?: \(\d+\))?)?)?",
            units,
        ):
            continue
        columns = [col.strip() for col in periods.split("|")]
        if len(columns) < 2 or not all(
            col in {q.lower(), f"fq{q[-1]}-{q[4:6]}"}
            for q, col in zip((quarter, _prior(quarter)), columns)
        ):
            continue
        label, *values = [
            v.strip() for v in re.sub(r"\$\s*\|", "$", _fold(quote)).split("|")
        ]
        if not _REVENUE.fullmatch(label) or len(values) != len(columns):
            continue
        a, b = (_USD_MILLIONS.fullmatch(v) for v in values[:2])
        if a and b:
            yield (
                Decimal(a[1].replace(",", "")),
                Decimal(b[1].replace(",", "")),
                number,
                quote,
            )


def _rounding_radius(amount):
    return Decimal(1).scaleb(amount.as_tuple().exponent) / 2


def _straddles(a, b, limit):
    """Allow half the last printed unit in either direction on each input."""
    if limit is None or limit <= -100:
        return False
    da, db = _rounding_radius(a), _rounding_radius(b)
    return (a - da) * 100 < (limit + 100) * (b + db) and (a + da) * 100 >= (
        limit + 100
    ) * (b - db)


def _revenue(rows, plan, document):
    """Explicit sequential comparison in an issuer's results highlights only."""
    target = plan.get("fiscal_quarter")
    raw_limit = plan.get("threshold")
    limit = None
    if raw_limit is not None:
        if not re.fullmatch(_NUMBER, str(raw_limit), re.ASCII):
            return _gap(rows[0], "invalid_threshold", "复核线应为环比增长百分数。")
        limit = Decimal(str(raw_limit).replace("−", "-"))
    lines = document["text"].splitlines()
    candidates = []
    for row in rows:
        line = _fold(row[1])
        pair = _PAIR.match(line, _REVENUE.match(line).end())
        if not pair or _OTHER_SCOPE.search(line):
            continue
        heading = _heading(lines, row[0])
        if not heading or (target and heading[0] != str(target).strip().upper()):
            continue
        if not _comparison_tail(line[pair.end() :], heading[0]):
            return _gap(
                row, "wrong_scope", "环比说明中的财季、比较期或合并口径无法核对。"
            )
        a, scale, b, other_scale = pair.groups()
        current, previous = (Decimal(x.replace(",", "")) for x in (a, b))
        if scale != other_scale or not previous:
            return _gap(
                row, "invalid_units", "两期营收数量级不同或上季收入为零，无法直接比较。"
            )
        candidates.append((current, previous, scale, heading, row))
    if not candidates:
        return _gap(
            rows[0],
            "wrong_scope",
            "未核到匹配财季的同口径两期营收与明确环比标记，不能用同比或预测替代。",
        )
    if len({(x, y, u, h[0]) for x, y, u, h, _ in candidates}) > 1:
        return _gap(
            candidates[0][-1], "conflicting_pairs", "多组营收对照不一致，请回看原表。"
        )
    current, previous, scale, (quarter, number, heading), row = candidates[0]
    basis = "公告摘要的舍入金额"
    check = {}
    caution = ""
    with localcontext(Context(prec=80)):
        # When a rounded headline could reverse the decision, change the
        # citation, units and calculation together or decline the comparison.
        boundary = _straddles(current, previous, limit)
        pairs = list(_reported_pairs(lines, rows, quarter))
        if len({(a, b) for a, b, _, _ in pairs}) > 1:
            return _gap(
                row, "conflicting_pairs", "同季合并表列出不同营收，须核对原件。"
            )
        if pairs:
            a, b, line_no, quote = pairs[0]
            multiplier = {
                "thousand": Decimal(".001"),
                "million": 1,
                "billion": 1000,
                "trillion": 1000000,
            }[scale]
            tolerance = [
                _rounding_radius(amount) * multiplier for amount in (current, previous)
            ]
            if not b or any(
                abs(raw - rounded * multiplier) > radius
                for raw, rounded, radius in zip(
                    (a, b), (current, previous), tolerance, strict=True
                )
            ):
                return _gap(
                    (line_no, quote),
                    "conflicting_pairs",
                    "原表与摘要营收超出舍入误差，须核对原件。",
                )
            check.update(
                statement_line=line_no,
                statement_quote=quote,
                statement_unit_line=line_no - 2,
                statement_unit_quote=lines[line_no - 3],
                statement_period_line=line_no - 1,
                statement_period_quote=lines[line_no - 2],
                statement_scale="million",
                statement_current=str(a),
                statement_previous=str(b),
            )
            if boundary and min(tolerance) >= Decimal(".5"):
                current, previous, scale = a, b, "million"
                row, basis = (line_no, quote), "季度原表的百万美元金额"
        if boundary and row[0] != check.get("statement_line"):
            # A public headline at coarser granularity than USD millions,
            # or evidence of another table, cannot settle a close comparison.
            table_present = any("|" in quote for _, quote in rows)
            if table_present or (
                document.get("source")
                and (
                    scale in {"billion", "trillion"}
                    or (current - previous) * 100 >= limit * previous
                )
            ):
                return _gap(
                    row,
                    "rounding_uncertain",
                    "摘要舍入区间跨越复核线，缺少可核对币种、财季和合并口径的高精度原表。",
                )
            # For a supplied pair of amounts with no alternative basis, show
            # the arithmetic as given. Do not silently dismiss a feed alert.
            caution = "若金额经过舍入，精度不足以判断是否触线，请核对原表。"
        delta = (current - previous) * 100
        # Never compare the rounded display value to the threshold.
        hit = limit is not None and delta < limit * previous
        display = (
            f"{delta / previous:.6f}"
            if boundary and check
            else f"{delta / previous:.2f}"
        )
    comparison = (
        "未设置复核线，请本人核对。"
        if limit is None
        else (f"{'低于' if hit else '未低于'}本人复核线 {_format(limit)}%。")
    )
    return _result(
        "review" if limit is None or hit else "quiet",
        "evidence_candidate"
        if limit is None or (caution and hit)
        else "triggered"
        if hit
        else "not_triggered",
        f"{quarter} 按{basis}复算，营收环比约 {display}%，{comparison}{caution}",
        row,
        value=display,
        unit="%",
        current=str(current),
        previous=str(previous),
        scale=scale,
        currency="USD",
        fiscal_quarter=quarter,
        formula=f"({current} / {previous} - 1) × 100",
        period_line=number,
        period_quote=heading,
        **check,
    )


_TOPICS = {
    "financing": (
        "融资",
        r"融资|发债|授信|\b(?:financing|debt offering|credit facility|funding round|notes offering)\b",
        r"完成|落地|交割|到账|已获|\b(?:closed|completed|secured|raised|closing of)\b",
    ),
    "acceptance": (
        "客户验收",
        r"客户验收|客户.{1,12}验收|\bcustomer acceptance\b",
        (
            r"(?:完成|通过|确认)(?:了)?客户验收|客户(?:已|正式|完成|通过)+(?:项目)?验收|"
            r"客户验收(?:已|正式)*(?:完成|通过|确认)|"
            r"\b(?:completed|confirmed|received|obtained) customer acceptance\b|"
            r"\bcustomer acceptance (?:has been |was )?(?:completed|confirmed|received|obtained)\b"
        ),
    ),
    "payment": (
        "客户回款",
        r"回款|客户.{0,10}(?:付款|款项|支付)|\b(?:customer payments?|payment from)\b",
        (
            r"(?:收到|完成|收回)(?:了)?(?:客户)?(?:回款|付款|款项)|(?:回款|款项)(?:已)?到账|"
            r"客户已(?:回款|付款|支付)|\b(?:received|collected|settled) (?:a )?(?:customer payments?|payment from)\b|"
            r"\bcustomer payments? (?:has been |was )?(?:received|collected|settled)\b"
        ),
    ),
    "hbm": (
        "高带宽存储器",
        r"\bhbm[0-9a-z]*\b|高带宽(?:内存|存储器)",
        r"营收|收入|出货|交付|量产|\b(?:revenues?|sales|shipments?|shipped|delivered|production)\b",
    ),
}
_UNCERTAIN = re.compile(
    r"计划|可能|拟|有望|预计|未|没有|不代表|待核|待验|待定|暂无|将|传闻|\?|"
    r"\b(?:plans?|may|might|could|will|expects?|expected|proposed|not|pending|no|seeks?|intends?|without)\b",
    re.ASCII,
)


def _event(pattern, label, action, rows):
    # Scope completion terms to a single clause. Receiving financing is
    # distinct from a customer's acceptance or receipt of a payment.
    for row in rows:
        for clause in re.split(
            r"[。!;,]|\.\s+|但|且|\b(?:while|but)\b", _fold(row[1]), flags=re.ASCII
        ):
            if not pattern.search(clause) or _UNCERTAIN.search(clause):
                continue
            if re.search(action, clause, re.ASCII):
                return _result(
                    "review",
                    "evidence_candidate",
                    f"找到{label}相关披露，需对照原判断核对范围与影响。",
                    row,
                )
    return _gap(
        rows[0], "unconfirmed", f"原文涉及{label}，未找到明确的相应事实，请补充依据。"
    )


def _scoped_event(pattern, topic, rows, lines, plan, document):
    target = str(plan.get("fiscal_quarter") or "").strip().upper()
    scope = {}
    if target:
        # Prefer an explicit period on the same source line to a section
        # heading. Undated candidates must not override a contradictory quarter.
        selected, unscoped, ambiguous = [], [], []
        section = None
        by_line = {}
        for row in rows:
            by_line.setdefault(row[0], []).append(row)
        for number, raw in enumerate(lines, 1):
            text = _fold(raw)
            periods = set(_periods(text))
            if number not in by_line:
                if (
                    periods
                    and len(text) <= 120
                    and not re.search(r"[。!?;]|\.\s", text)
                ):
                    section = (periods, number, raw)
                continue
            for row in by_line[number]:
                if not periods and not section:
                    unscoped.append(row)
                    continue
                seen, line, quote = (periods, number, row[1]) if periods else section
                if target not in seen:
                    continue
                if len(seen) != 1:
                    ambiguous.append(row)
                    continue
                selected.append(row)
                scope[number] = {
                    "fiscal_quarter": target,
                    "period_line": line,
                    "period_quote": quote,
                }
        if not selected and ambiguous:
            return _gap(
                ambiguous[0],
                "wrong_scope",
                "同一条披露涉及多个财季，无法确认事件所属期间。",
            )
        if not selected and len(unscoped) != len(rows):
            return _unrelated("原文事件财季与监控财季不符。") | {"code": "wrong_scope"}
        rows = selected or unscoped
    if failure := _timing(document, plan, rows[0]):
        return failure
    if topic == "keyword":
        result = _result(
            "review",
            "term_match",
            "原文含指定观察词，仅供本人核对，不代表条件已兑现。",
            rows[0],
        )
    else:
        label, _, action = _TOPICS[topic]
        result = _event(pattern, label, action, rows)
    if target:
        if scope:
            result.update(scope[result["line"]])
        else:
            result["reason"] += "未核实事件所属财季，不能据此确认当季条件。"
    return result


def evaluate(document: dict, plan: dict) -> dict:
    """Retrieve a verbatim line, then check timing and a single confirmed topic.

    The caller authenticates the document and binds the venue-qualified symbol.
    No input mutation, I/O, caller-dependent clock or personal cross-plan state.
    """
    symbol = str(document.get("symbol") or "").strip().upper()
    if not symbol or symbol != str(plan.get("symbol") or "").strip().upper():
        return _unrelated("不属于计划指定的交易工具。")
    topic = plan.get("topic")
    if topic == "guidance":
        pattern = _MARGIN
    elif topic == "revenue":
        pattern = _REVENUE
    elif topic == "keyword":
        term = str(plan.get("term") or "").strip()
        if not term:
            return _gap(None, "missing_term", "缺少本人确认的观察词。")
        pattern = re.compile(re.escape(_fold(term)))
    elif topic in _TOPICS:
        _, trigger, _ = _TOPICS[topic]
        pattern = re.compile(trigger, re.ASCII)
    else:
        return _unrelated("计划未配置可检查的主题。")

    rows = []
    oversized = None
    lines = str(document.get("text") or "").splitlines()
    fiscal = str(plan.get("fiscal_quarter") or "").strip().upper()
    withdrawal = (
        _withdrawal(_fold(str(document.get("title") or "")), fiscal)
        if topic == "guidance"
        else None
    )
    warning = None
    for i, raw in enumerate(lines, 1):
        for passage in _passages(raw):
            text = _fold(passage)
            # A correction can quote the original figures verbatim in a
            # separate paragraph. Check the document BEFORE trusting the row.
            if (
                topic == "guidance"
                and (code := _withdrawal(text, fiscal))
                and (not withdrawal or code == "withdrawn")
            ):
                withdrawal = code
                warning = (i, passage) if len(passage) <= 2000 else None
            if pattern.search(text):
                if len(passage) > 2000:
                    oversized = i
                else:
                    rows.append((i, passage))
    if not rows:
        if oversized is not None:
            return _gap(None, "long_quote", f"第 {oversized} 行过长，需核对原始段落。")
        return _unrelated()
    if topic not in {"guidance", "revenue"}:
        return _scoped_event(pattern, topic, rows, lines, plan, document)
    if failure := _timing(document, plan, rows[0]):
        return failure
    if topic == "guidance":
        if withdrawal:
            if withdrawal == "withdrawn":
                # The year/quarter may be on a separate heading or attached
                # only to a quotation. A mixed document cannot cancel a wait.
                context = _fold(
                    str(document.get("title") or "") + "\n" + document["text"]
                )
                if set(_periods(context)) - {fiscal} or any(
                    not fiscal.endswith("Q" + q)
                    for q in re.findall(r"\bq([1-4])\b", context, re.ASCII)
                ):
                    withdrawal = "withdrawal_uncertain"
            return _gap(
                warning or rows[0],
                withdrawal,
                "原件提示撤回、暂停或旧版引述，请核对指引版本，不能沿用引述旧值。",
            )
        return _guidance(rows, plan)
    return _revenue(rows, plan, document)
