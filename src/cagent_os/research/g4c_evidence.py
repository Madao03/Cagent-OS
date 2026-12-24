"""Time- and candidate-bound review evidence for the P2b comparison.

The caller supplies *server-side* records already scoped by owner and edition.
Neither a quote nor model provenance may be asserted in a client request.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from .contracts import fingerprint
from .g1_market import session
from .g2_analysis import MODEL as CLASSIFIER
from .g2_local_model import MODEL as PASSAGE_SELECTOR
from .g2_strategy import P2bConfig
from .g2_strategy_data import AMD, MU, NVDA, SPY

_DEFAULT = P2bConfig().version
_FIXTURE = "合成审查卡 v1 · 未调用模型"
_ACTIONS = ("include", "skip", "veto")
_DOC = ("doc_id", "revision", "title", "locator", "quote")
_REVIEW = ("model", "ai", "ai_at", "ai_reason")
_INITIAL = ("initial", "initial_at", "initial_note")
_FINAL = ("human", "human_at", "reason")
_TIMES = ("published_at", "received_at", "available_at")
_DAY = timedelta(days=1)


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(UTC) if at.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _window(day):
    """Use the exchange calendar, including holidays, early closes and DST."""
    try:
        today = date.fromisoformat(day["date"])
        span = session(SPY, today)
        if not span or _time(day["close_time"]) != span[1]:
            return None, None
        tomorrow = today + _DAY
        while not (next_session := session(SPY, tomorrow)):
            tomorrow += _DAY
        return span[1], next_session[0]
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, None


def binding(day, signal):
    """Identity excludes opinions, subsequent trades and performance."""
    key = {
        "date": day["date"],
        "instrument": signal["instrument"],
        "signal_date": signal["signal_date"],
        "version": day.get("version", _DEFAULT),
    }
    inputs = {
        k: day.get(k)
        for k in (
            "close_time",
            "universe",
            "revision",
            "available_at",
            "effective_on",
            "members",
            "member_details",
            "coverage",
            "br100_pct",
            "br_change_pp",
            "pause_left",
            "slots",
        )
    }
    inputs["signal"] = {k: v for k, v in signal.items() if k != "responses"}
    return dict(key, candidate_id=fingerprint(inputs | key))


def _triggers(days):
    for day in days:
        for signal in day["signals"]:
            if signal["state"] == "triggered":
                yield day, signal


def _reference(record):
    # Verify a frozen synthetic quote against its own edition. Never recreate
    # an old card using today's fixture text in order to validate that card.
    data = {
        k: record[k] for k in ("candidate_id", "revision", "title", "locator", "quote")
    }
    return "fixture/" + fingerprint(data)


def _case(day, signal):
    """Scripted inputs. Never read future bars, dispositions, NAV or returns."""
    close, _ = _window(day)
    if close is None:
        raise ValueError("合成审查缺少有效的美股收盘时点")
    symbol = signal["instrument"]
    if symbol == AMD:
        title = "演练甲公司 · 季度交付说明"
        locator = "交付说明 §3 · 验收清单"
        quote = "本季首批交付已经客户验收，下一批交付时间维持原计划。"
        grade, ai_reason = "PASS", "首批已验收，当前材料支持继续观察交付。"
        initial_note = "按原计划跟踪客户验收。"
        final, reason = "skip", "首批验收未覆盖后续批次，本轮跳过，等待第二批确认。"
    elif symbol == NVDA:
        title = "演练乙公司 · 按市价增发公告"
        locator = "融资公告 §2 · 发行额度"
        quote = "公司批准按市价增发的额度上限，实际发行数量将在后续报告中披露。"
        grade, ai_reason = "WARN", "发行上限已披露，实际股数和稀释幅度仍待核实。"
        initial_note = "回踩成立，计划纳入模拟组合。"
        final, reason = (
            "veto",
            "核对融资公告第 2 节后，因实际稀释幅度未知，否决本轮新增。",
        )
    else:
        title = "演练丙公司 · 交付情况更新"
        locator = "订单更新 §1 · 确认进度"
        quote = "新增订单仍待验收，确认收入的季度尚未明确。"
        grade, ai_reason = "WARN", "签约不代表收入已确认，等待验收记录。"
        initial_note = "跟踪订单能否兑现。"
        final, reason = "skip", "等验收记录后重新评估。"
    published = close - 3 * _DAY
    # The last MU card deliberately cites an unavailable release. The validator
    # must withhold both conclusions, even though the text was pre-generated.
    if symbol == MU:
        published = close + _DAY
    record = {
        **binding(day, signal),
        "source": "fixture",
        "model": _FIXTURE,
        "ai": grade,
        "ai_at": (close + timedelta(minutes=45)).isoformat(),
        "ai_reason": ai_reason,
        "initial": "include",
        "initial_at": (close + timedelta(minutes=40)).isoformat(),
        "initial_note": initial_note,
        "human": final,
        "human_at": (close + timedelta(minutes=50)).isoformat(),
        "reason": reason,
        "revision": 1,
        "title": title,
        "locator": locator,
        "quote": quote,
        "published_at": published.isoformat(),
        "received_at": (published + timedelta(minutes=2)).isoformat(),
        "available_at": (published + timedelta(minutes=3)).isoformat(),
    }
    return dict(record, doc_id=_reference(record))


def fixture(days):
    """Independent synthetic examples for all triggers, including the last day."""
    return [_case(day, sig) for day, sig in _triggers(days)]


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _check_doc(record, close):
    published, received, available = (_time(record.get(k)) for k in _TIMES)
    if not (published and received and available):
        return "原件缺少带时区的披露、取得或可用时间"
    if max(published, received, available) > close:
        return "收盘时原件尚未披露或取得，之后的信息另存"
    if not close - 30 * _DAY <= published <= received <= available:
        return "原件超出近 30 日或披露、取得、可用时间顺序不符"
    revision = record.get("revision")
    if type(revision) is not int or revision < 1:
        return "缺少原件版本"
    if not all(_text(record.get(k)) for k in ("doc_id", "title", "quote", "locator")):
        return "缺原件编号、标题、引文或定位"
    return None


def _observed(day, signal, close, opening):
    """The selection also depends on which other stocks were visible."""
    if (
        signal.get("trigger_date") != day["date"]
        or not _text(signal.get("signal_date"))
        or not _text(signal.get("expiry_date"))
        or not signal["signal_date"] < day["date"] <= signal["expiry_date"]
    ):
        return None
    stamps = [_time(signal.get("observed_at"))]
    stamps.extend(
        _time(item.get("observed_at")) for item in day.get("member_details", [])
    )
    if any(not t or t < close for t in stamps):
        return None
    if day.get("available_at") is not None:
        stamps.append(_time(day["available_at"]))
    if any(not t or t >= opening for t in stamps):
        return None
    return max(stamps)


def _review(day, signal, row, record, synthetic, close, opening):
    gaps = row["gaps"]
    source = record.get("source")
    if source not in ("fixture", "model", "rule"):
        gaps.append("缺同期审查")
        return
    row["source"] = source
    if (source == "fixture" and not synthetic) or (source == "model" and synthetic):
        gaps.append("审查来源与行情样本不符")
        return
    observed = _observed(day, signal, close, opening)
    if not observed:
        gaps.append("触发日超出锁定窗口，或缺次开前可用的行情、成分版本")
        return
    # Independent opinions may be entered before or after model generation.
    # Who is allowed to *see* a review is controlled by the edition gate in G2.
    initial = _time(record.get("initial_at"))
    first = record.get("initial")
    if first in _ACTIONS and initial and observed <= initial < opening:
        row.update({k: record.get(k) for k in _INITIAL})
    else:
        gaps.append("缺次开前的独立初判")
    row.update({k: record.get(k) for k in _TIMES})
    doc_error = _check_doc(record, close)
    if doc_error:
        gaps.append(doc_error)
    elif source == "fixture" and record["doc_id"] != _reference(record):
        gaps.append("合成原件与候选绑定不符")
        return
    else:
        row.update({k: record[k] for k in _DOC})
    ai_at = _time(record.get("ai_at"))
    if not ai_at or not observed <= ai_at < opening:
        gaps.append("审查不在行情可用后至次开前")
        return
    if source == "rule":
        row["rule_grade"] = record.get("rule_grade") or record.get("ai")
        row["model"] = record.get("model")
        row["ai_at"] = record["ai_at"]
        gaps.append("仅有规则提示，缺同期模型审查")
        return
    if doc_error:
        return
    model = record.get("model")
    if (
        not _text(model)
        or (source == "fixture" and model != _FIXTURE)
        or (
            source == "model"
            and (
                model in (CLASSIFIER, PASSAGE_SELECTOR)
                or record["doc_id"].startswith("fixture/")
                or any(
                    token in model.casefold()
                    for token in ("合成", "规则", "分类", "fixture", "rule", "nb/")
                )
            )
        )
    ):
        gaps.append("模型来源或版本不符，不能把规则或演练意见当作模型审查")
        return
    if record.get("ai") not in ("PASS", "WARN", "VETO") or not _text(
        record.get("ai_reason")
    ):
        gaps.append("缺模型分级或依据")
        return
    row.update({k: record[k] for k in _REVIEW})
    final = _time(record.get("human_at"))
    if not row["initial"] or not final or not max(initial, ai_at) <= final < opening:
        gaps.append("终判需在初判和审查后、次开前作出")
        return
    if record.get("human") not in _ACTIONS or not _text(record.get("reason")):
        gaps.append("缺人工终判或理由")
        return
    row.update({k: record[k] for k in _FINAL})


def validate(days, records, *, synthetic=False):
    """Return typed decisions for scoring and traceable rows for inspection.

    Material that cannot be verified is missing, never an implicit veto.
    Distinct decisions for one binding are not silently resolved by input order.
    """
    indexed = {}
    for record in records:
        if isinstance(record, dict) and _text(record.get("candidate_id")):
            group = indexed.setdefault(record["candidate_id"], [])
            if record not in group:
                group.append(record)
    dates = {d["date"] for d in days}
    opinions, rows = {}, []
    for day, signal in _triggers(days):
        key = binding(day, signal)
        row = {
            **dict.fromkeys(
                (*_DOC, *_TIMES, *_REVIEW, *_INITIAL, *_FINAL, "rule_grade")
            ),
            **key,
        }
        close, opening = _window(day)
        eligible = bool(opening and opening.date().isoformat() in dates)
        row.update(
            source="missing",
            close_time=day["close_time"],
            next_open=opening.isoformat() if opening else None,
            eligible=eligible,
            gaps=[],
        )
        matches = [
            r
            for r in indexed.get(key["candidate_id"], [])
            if all(r.get(k) == v for k, v in key.items())
        ]
        if close and opening and len(matches) > 1:
            # A later correction cannot turn an earlier valid card into an
            # ambiguity. Keep the original if a later release is appended.
            matches = [
                r
                for r in matches
                if all((_time(r.get(k)) or close) <= close for k in _TIMES)
                and all(
                    (_time(r.get(k)) or close) < opening
                    for k in ("ai_at", "initial_at", "human_at")
                )
            ]
        if not close or not opening:
            row["gaps"].append("缺可核对的收盘或下次开盘时间")
        elif not matches:
            row["gaps"].append("缺与本日候选、锁定日和规则版本一致的审查")
        elif len(matches) > 1:
            row["gaps"].append("同一候选存在冲突记录，待核对")
        else:
            _review(day, signal, row, matches[0], synthetic, close, opening)
        if not eligible:
            row["gaps"].append("窗口内缺下一次开盘，不计入可执行样本")
        opinions[(day["date"], signal["instrument"])] = {
            k: row[k] for k in ("ai", "human", "source")
        }
        rows.append(row)
    return opinions, rows
