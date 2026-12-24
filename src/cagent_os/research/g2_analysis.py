"""Evidence-first, on-device triage. No financial number or decision is inferred by a model."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import UTC, datetime, timedelta

from .contracts import fingerprint
from .portfolio import canonical_instrument

# Small bilingual, synthetic training corpus. This is a document classifier, NOT
# a return predictor. Freeze the model/version with each extractive report.
_TRAIN = {
    "guidance": (
        "公司业绩展望 毛利率指引下调 撤回盈利预测 利润预期下降 上调收入指引 维持指引不变",
        "management outlook expects gross margin revenue guidance raised lowered withdrawn forecast estimates revised",
        "公司预计下一季营收 销售预期 调整指引 盈利预测修正 业绩预告",
    ),
    "delivery": (
        "订单交付客户验收推迟 新产品量产延迟 出货进度 HBM需求走弱 库存积压 合同取消",
        "customer acceptance shipment deliveries delayed demand supply inventory orders backlog production capacity",
        "需求增长 新增订单尚待验收 供货出货量 合同签署 产能扩张 交付周期",
    ),
    "capital": (
        "增发融资 股份稀释 限售股解禁 减持 股票发行 股本 批准增发额度 可转债",
        "dilution diluted shares placement offering ATM issuance convertible securities capital raise lockup",
        "股票回购 新发行股份 增发上限 实际发行量 股权融资",
    ),
    "results": (
        "财报披露季度收入 净利润 经营现金流 每股收益 营收同比环比增长",
        "financial results reported quarterly revenue operating income cash flows earnings per share fiscal quarter",
        "公司业绩公告 营业利润 营业成本 财务报表 数据中心业务收入",
    ),
    "macro": (
        "利率通胀 央行货币政策 美联储 加息 降息 基准利率 流动性",
        "federal reserve monetary policy inflation committee interest rates employment markets",
    ),
}
MODEL = "本机文本分类 · NB/" + fingerprint(_TRAIN)[:7]
TOPICS = {
    "guidance": (
        "预期变化",
        "同一财季、同一口径下，指引和原有预期相差多少？核对是否已撤回。",
    ),
    "delivery": (
        "订单与兑现",
        "区分签约、交付、验收和收入确认。客户验收能否按期完成？",
    ),
    "capital": ("融资与稀释", "分清授权额度和实际发行。核对已发行股数与每股影响。"),
    "results": ("经营结果", "对照上一期同口径的量价、毛利和现金流，增长来自哪里？"),
    "macro": ("市场环境", "核对利率变化时点和同业表现，避免把共同行情归给单只股票。"),
    "unknown": ("待核实", "寻找可定位的原始披露，核对发生时间与业务影响。"),
}
_SEMIS = {"NASDAQ:NVDA", "NASDAQ:MU", "NASDAQ:AMD"}
_INACTIVE = {"cancelled", "expired", "lot_closed"}
_CUE = re.compile(
    r"推迟|取消|下调|延迟|下降|稀释|撤[回销]|不再|尚未|走弱|延期|积压|"
    r"\b(?:delayed?|declined?|withdraw\w*|no longer|reduced?|lowered?|cancel\w*)\b",
    re.IGNORECASE,
)


def _tokens(text):
    words = set(re.findall(r"[a-z]{3,}", text.casefold()))
    for block in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(block[i : i + 2] for i in range(len(block) - 1))
    return words


def _fit():
    counts = {
        k: Counter(w for line in lines for w in _tokens(line))
        for k, lines in _TRAIN.items()
    }
    vocab = set().union(*counts.values())
    return {
        k: {w: math.log((c[w] + 1) / (c.total() + len(vocab))) for w in vocab}
        for k, c in counts.items()
    }, vocab


_WEIGHTS, _VOCAB = _fit()


def classify(text):
    known = _tokens(text) & _VOCAB
    if len(known) < 2 and not any(len(v) > 5 for v in known):
        return "unknown"
    scores = sorted(
        (math.fsum(table[w] for w in known), k) for k, table in _WEIGHTS.items()
    )
    if scores[-1][0] - scores[-2][0] < 0.3:
        return "unknown"
    return scores[-1][1]


def instant(value):
    if not value:
        return None
    t = datetime.fromisoformat(value)
    return t.astimezone(UTC) if t.tzinfo else None


def relative(quote, other):
    """Use the same two closes, currency, usable revisions and exchange window."""
    pair = []
    for item in (quote, other):
        rows = item.get("periods", {}).get("1d", [])
        if (
            item.get("status") != "ok"
            or item.get("change_pct") is None
            or len(rows) < 2
        ):
            return None
        pair.append([row["ends_at"] for row in rows[-2:]])
    if (
        pair[0] != pair[1]
        or not quote.get("currency")
        or quote["currency"] != other.get("currency")
    ):
        return None
    return round(quote["change_pct"] - other["change_pct"], 5)


def attribution(quotes, symbol):
    q = quotes.get(symbol, {})
    bars = q.get("periods", {}).get("1d", [])
    end = q.get("as_of")
    valid = (
        q.get("status") == "ok" and len(bars) >= 2 and q.get("change_pct") is not None
    )
    spy, soxx = quotes.get("NYSE:SPY", {}), quotes.get("NASDAQ:SOXX", {})
    market = relative(q, spy) if symbol.startswith(("NASDAQ:", "NYSE:")) else None
    sector = relative(q, soxx) if symbol in _SEMIS else None
    spread = relative(soxx, spy) if sector is not None and market is not None else None
    if not valid:
        explain = "缺同一窗口的完整收盘数据，暂不能拆解波动。"
    elif sector is not None and spread is not None:
        explain = (
            "个股与行业同向。"
            if q["change_pct"] * soxx["change_pct"] > 0
            else "个股与行业方向有差异。"
        )
        explain += (
            "相对行业的差异更大，优先核对公司材料。"
            if abs(sector) > abs(spread)
            else "先比较板块和大盘，再追查公司变化。"
        )
    else:
        explain = "缺同窗的可比市场或行业基准，保留可核实的行情。"
    return {
        "instrument": symbol,
        "as_of": end,
        "source": q.get("source"),
        "start": bars[-2]["ends_at"] if valid else None,
        "change": q["change_pct"] if valid else None,
        "market": spy["change_pct"] if market is not None else None,
        "sector": soxx["change_pct"] if sector is not None else None,
        "vs_market": market,
        "sector_spread": spread,
        "residual": sector,
        "explain": explain,
        "reason": q.get("reason"),
        "status": q.get("status", "missing"),
        "revisions": [
            {
                key: b.get(key)
                for key in ("ends_at", "available_at", "close", "revision")
            }
            for b in bars[-2:]
        ],
    }


def context(board, symbol):
    """Keep distinct batches, tasks, report versions and judgments distinct."""
    views = []
    origins = board.get("strategy_origins", {})
    for view in board["g3"]["memory"]["items"]:
        origin = origins.get(view.get("task_id"))
        if origin == "demo":
            continue
        if view["instrument"] == symbol:
            views.append(
                {
                    "kind": "回放判断" if origin == "sample" else "判断",
                    "version": view["version"],
                    "label": view["report_id"],
                    "thesis": view["hypothesis"],
                    "counter": view["disproof"],
                    "next": view["next_step"],
                    "at": view["at"],
                    "task_id": view.get("task_id"),
                }
            )
    for plan in board["g1"]["plan"]["plans"]:
        if origins.get(plan["task_id"]) == "demo":
            continue
        if plan["instrument"] == symbol and plan["state"] not in _INACTIVE:
            views.append(
                {
                    "kind": "计划",
                    "label": plan.get("lot") or symbol,
                    "version": plan["plan_id"],
                    "thesis": plan["thesis"],
                    "counter": plan["invalidation"],
                    "next": plan["next_question"],
                    "task_id": plan["task_id"],
                    "at": plan["created_at"],
                    "state": plan["state"],
                }
            )
    for row in board["items"]:
        if (
            canonical_instrument(row["instrument"]) != symbol
            or row.get("status") == "cancelled"
        ):
            continue
        origin = origins.get(row["task_id"])
        if origin == "demo":
            continue
        item = board["day"]["contexts"].get(row["task_id"], {})
        if item.get("judgment"):
            views.append(
                {
                    "kind": "事后回放课题" if origin == "sample" else "课题",
                    "label": row["target"].get("question") or row["lot"],
                    "version": row["version"],
                    "thesis": item["judgment"],
                    "counter": item.get("disproof"),
                    "next": item.get("waiting_for"),
                    "task_id": row["task_id"],
                }
            )
    return views


def window(item, price):
    public = instant(item.get("published_at"))
    end = instant(price.get("as_of"))
    start = instant(price.get("start"))
    if public is None:
        return "公开时点不明"
    if end and public > end:
        return "收盘后披露"
    if not start or not end:
        return "行情窗口不完整"
    if public <= start:
        return "前收前已公开"
    available = instant(item["available_at"])
    return "窗口内公开 · 事后收到" if available > end else "窗口内可见"


def _annotate(item, price, memory, *, topic=None):
    # Keep the quote, ID and paragraph from the index together.
    text = item["excerpt"]
    terms = _tokens(text)
    score = max(
        (
            (
                len(
                    terms
                    & _tokens(
                        " ".join(v.get(k) or "" for k in ("thesis", "counter", "next"))
                    )
                ),
                -i,
            )
            for i, v in enumerate(memory)
        ),
        default=(0, 0),
    )
    topic = topic or classify(text)
    label, question = TOPICS[topic]
    risk = bool(_CUE.search(text))
    return {
        **item,
        "category": label,
        "topic_id": topic,
        "question": question,
        "window": window(item, price),
        "memory_index": -score[1] if score[0] else None,
        "cue": "反证线索，需核对上下文和否定词" if risk else "待交叉核对",
        "risk": risk,
    }


# A review uses independent, explicit retrieval rules. The desk's topic
# classifier is single-label and intentionally stays separate.
_REVIEW_RULES = {
    "guidance": re.compile(
        r"指引|业绩展望|盈利预期|利润预期|业绩预告|盈利预测|收入预测|毛利率预测|上调预期|下调预期|"
        r"\b(?:guidance|outlook|forecasts?|(?:earnings|profit|margin|revenue) estimates?)\b",
        re.IGNORECASE,
    ),
    "delivery": re.compile(
        r"订单|交付|验收|出货|量产|合同(?:签署|取消|终止)|履约|在手合同|客户需求|产能扩张|"
        r"\b(?:orders?|shipments?|deliver(?:y|ies|ed)|backlog|customer acceptance|production ramp)\b",
        re.IGNORECASE,
    ),
    "capital": re.compile(
        r"增发|稀释|限售股|解禁|减持|实际发行量|股本|可转债|股权融资|股票发行|发行(?:新股|股份|股票)|"
        r"\b(?:dilution|dilutive|diluted shares|issuance|lock[ -]?up|"
        r"(?:equity|stock|share|secondary) offering|convertible (?:notes|bonds)|at[ -]the[ -]market|ATM)\b",
        re.IGNORECASE,
    ),
}
_REVIEW_LABELS = {
    "guidance": "盈利预期",
    "delivery": "催化持续性",
    "capital": "结构风险",
}
_REVIEW_MODEL = (
    "本机规则筛查 / "
    + fingerprint({k: v.pattern for k, v in _REVIEW_RULES.items()})[:8]
)
_REVIEW_DOCUMENT_LIMIT = 120
_REVIEW_PARAGRAPH_LIMIT = 4096


def strategy_evidence(docs):
    """Read each scoped paragraph, retaining one exact, time-bound citation per axis."""
    best = {}
    documents = paragraphs = 0
    truncated = len(docs) > _REVIEW_DOCUMENT_LIMIT
    for doc in docs[:_REVIEW_DOCUMENT_LIMIT]:
        if paragraphs == _REVIEW_PARAGRAPH_LIMIT:
            truncated = True
            break
        documents += 1
        for number, line in enumerate(doc["text"].splitlines(), start=1):
            if paragraphs == _REVIEW_PARAGRAPH_LIMIT:
                truncated = True
                break
            paragraphs += 1
            for topic, pattern in _REVIEW_RULES.items():
                match = pattern.search(line)
                if not match:
                    continue
                offset = max(0, min(match.start() - 60, len(line) - 220))
                excerpt = line[offset : offset + 220]
                # Prefer distinct cues rather than repeated words. Input is
                # already newest first, so equal scores retain the fresher item.
                score = len({word.casefold() for word in pattern.findall(excerpt)})
                if topic in best and best[topic][0] >= score:
                    continue
                metadata = {
                    k: v
                    for k, v in doc.items()
                    if k not in {"text", "original", "thread"}
                }
                hit = _annotate(
                    metadata
                    | {
                        "paragraph": number,
                        "excerpt": excerpt,
                        "offset": offset,
                        "excerpt_truncated": len(line) > 220,
                    },
                    {},
                    [],
                    topic=topic,
                )
                best[topic] = (score, hit)
    missing = "truncated" if truncated else "no_match" if documents else "unavailable"
    checks = [
        {
            "name": name,
            "question": TOPICS[topic][1],
            "evidence": best[topic][1] if topic in best else None,
            "status": "matched" if topic in best else missing,
        }
        for topic, name in _REVIEW_LABELS.items()
    ]
    return {
        "checks": checks,
        "grade": "WARN" if best else "待补证",
        "model": _REVIEW_MODEL,
        "source": "rule",
        "status": "matched" if best and not truncated else missing,
        "truncated": truncated,
        "documents": documents,
        "total_documents": len(docs),
        "paragraphs": paragraphs,
    }


def review(items):
    # Absence of coverage can never constitute a pass.
    fields = [
        ("盈利预期", "guidance"),
        ("催化持续性", "delivery"),
        ("结构风险", "capital"),
    ]
    checks = []
    for name, k in fields:
        match = next((x for x in items if x["topic_id"] == k), None)
        checks.append({"name": name, "question": TOPICS[k][1], "evidence": match})
    return {"checks": checks, "grade": "WARN" if items else "待补证", "model": MODEL}


def _checks(board, symbol, evidence):
    """Only attach a rule to the exact current SEC version which generated it."""
    checks = []
    for match in board["day"].get("brief", {}).get("items", []):
        if (
            match["instrument"] != symbol
            or match["symbol"] != symbol
            or match["status"] not in {"review", "due", "gap", "quiet", "waiting"}
        ):
            continue
        source = next(
            (
                d
                for d in evidence
                if d["kind"] == "sec"
                and d["origin_id"] == match["doc_id"]
                and d["revision"] == match["edition"]
                and d["is_latest"]
            ),
            None,
        )
        if not source:
            continue
        rule = match["rule"]
        checks.append(
            {
                "id": match["id"],
                "document": source["id"],
                "task_id": match["task_id"],
                "status": match["status"],
                "thesis": match["baseline"]["thesis"],
                "reason": rule["reason"],
                "formula": rule.get("formula"),
                "line": rule.get("line"),
                "quote": rule.get("quote"),
                "topic": match["baseline"]["topic"],
            }
        )
    return checks


def build_report(board, snapshot, now, search):
    refs = {
        canonical_instrument(x["instrument"])
        for x in board["watchlist"]
        if not x["instrument"].upper().startswith("CASH:")
    }
    lots = [p for p in board["g1"]["book"]["positions"] if not p["is_cash"]]
    held = {p["instrument"] for p in lots}
    rows = []
    for symbol in sorted(refs | held):
        price = attribution(board["g1"]["quotes"], symbol)
        memory = context(board, symbol)
        search_terms = " ".join(
            v.get(k) or "" for v in memory[:4] for k in ("thesis", "counter", "next")
        )
        by_doc = {}
        if search_terms.strip():
            for hit in search(symbol, search_terms[:160]):
                if symbol in hit["instruments"]:
                    by_doc.setdefault(hit["id"], hit)
        for event in snapshot["events"]:
            for x in event["evidence"]:
                if symbol in x["instruments"]:
                    by_doc.setdefault(x["id"], x)
        annotated = [
            _annotate(x, price, memory)
            for x in by_doc.values()
            if now - timedelta(days=30) <= instant(x["available_at"]) <= now
        ]
        checks = _checks(board, symbol, annotated)
        urgent = {
            v["document"] for v in checks if v["status"] in {"review", "due", "gap"}
        }
        annotated.sort(
            key=lambda x: (x["id"] in urgent, x["available_at"], x["risk"]),
            reverse=True,
        )
        links = annotated[:6]
        head = next((x for x in links if x["risk"]), next(iter(links), None))
        todo = (
            head["question"]
            if head
            else next((v["next"] for v in memory if v.get("next")), None)
            or (
                "核实行情缺口与来源。"
                if price["change"] is None
                else "补充同一时段的公司披露与同业证据。"
            )
        )
        if any(v["document"] in urgent and v["topic"] == "revenue" for v in checks):
            todo = "拆分出货、价格和产品组合，核对本季变化能否支持原有收入假设。"
        rows.append(
            {
                **price,
                "checks": checks,
                "urgent": bool(urgent),
                "held": symbol in held,
                "watch": symbol in refs,
                "memory": memory,
                "evidence": links,
                "question": todo,
                "risk": any(x["risk"] for x in links),
                "lots": [
                    {
                        k: p.get(k)
                        for k in (
                            "lot",
                            "lot_id",
                            "currency",
                            "daily_pnl",
                            "contribution_pct",
                        )
                    }
                    for p in lots
                    if p["instrument"] == symbol
                ],
            }
        )
    rows.sort(
        key=lambda r: (
            not r["held"],
            not r["urgent"],
            not r["risk"],
            -abs(r["change"] or 0),
        )
    )
    topics = Counter(
        classify(x["title"] + " " + x["excerpt"])
        for e in snapshot["events"]
        for x in e["evidence"][:1]
    )
    return {
        "rows": rows,
        "topics": [
            [TOPICS[k][0], n] for k, n in topics.most_common() if k != "unknown"
        ],
        "model": MODEL,
        "counts": snapshot["counts"],
        "truncated": snapshot["truncated"],
        "events": snapshot["events"],
        "sources": snapshot["sources"],
        "activity": [
            {
                "id": v["id"],
                "available_at": v["available_at"],
                "symbols": v["instruments"],
            }
            for v in snapshot["events"]
        ],
    }


def demo_inputs(at):
    def row(title, text, days, locator):
        return {
            "source": "虚构公司",
            "kind": "synthetic",
            "title": title,
            "text": text,
            "published_at": (at - timedelta(days=days)).isoformat(),
            "locator": locator,
            "instruments": ["NASDAQ:MU"],
        }

    order = row(
        "客户订单进展",
        "新增订单尚待客户验收，交付推迟。收入确认时间尚未确定。",
        8,
        "业绩会问答 §3",
    )
    return [
        order,
        dict(order, source="虚构转载", locator="新闻摘要 §2"),
        row(
            "融资计划",
            "公司获准增发股票，公告仅披露增发上限，实际发行量未知。",
            3,
            "融资公告 §2",
        ),
        row(
            "季度展望",
            "管理层维持毛利率指引不变。缺少可比盈利预测修正记录。",
            1,
            "季度展望 §1",
        ),
    ]
