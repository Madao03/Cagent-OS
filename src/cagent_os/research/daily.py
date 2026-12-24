"""Owner-only daily projection over desk facts, declared lots and intake.

The three clocks are independent: provider coverage, personal reading progress
and disposition. A text match is never promoted into a verified fact or a fill.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from .notebook_lookup import Draft, triage
from .portfolio import canonical_instrument, related_to


def _recent(stamp: str | None, since: str | None) -> bool:
    return bool(
        stamp
        and (not since or datetime.fromisoformat(stamp) > datetime.fromisoformat(since))
    )


def _baseline(item: dict, book: dict, actions: list[dict], plan: dict) -> dict:
    card = next(iter(book["cards"]), None)
    opinions = [
        a
        for a in actions
        if a["task_id"] == item["task_id"] and a["action"] == "opinion"
    ]
    # The brief writes only an explicit 'revise' as an opinion. Other
    # personal notes never supersede an already confirmed judgment.
    revision = max(
        (a for a in opinions if (a.get("scope") or "").startswith("brief:")),
        key=lambda a: datetime.fromisoformat(a["at"]),
        default=None,
    )
    revised = bool(
        revision
        and (
            not card
            or datetime.fromisoformat(revision["at"])
            > datetime.fromisoformat(card["at"])
        )
    )
    signed = revision if revised else card
    opinion = next(iter(opinions), None)
    baseline = (
        signed["note"]
        if revised
        else signed["thesis"]
        if signed
        else opinion["note"]
        if opinion
        else plan.get("judgment", "")
    )
    later_note = (
        opinion["note"]
        if signed
        and opinion
        and datetime.fromisoformat(opinion["at"]) > datetime.fromisoformat(signed["at"])
        else None
    )
    return {
        "judgment": baseline,
        "later_note": later_note,
        "disproof": card["disproof"] if card and not revised else None,
        "card_wait": bool(card and card["decision"] == "wait" and not card["review"]),
        "waiting_for": card["next_step"] if card and not card["review"] else None,
        "due": card["due"] if card and not card["review"] else None,
        "reviewed": bool(card and card["review"]),
        "card_id": card["id"] if card else None,
    }


def project_day(
    board: dict, portfolio: dict, books: dict, feed: dict, due: list[dict], plans: dict
) -> dict:
    """Return only references to already authorized items, never matching by display name."""
    since = board["checkpoint"]
    live = [p for p in portfolio["positions"] if p["quantity"] != "0"]
    held = {(p["instrument"], p["lot"]): p.get("lot_id") for p in live}
    exited = {
        (p["instrument"], p["lot"])
        for p in portfolio["positions"]
        if p["quantity"] == "0"
    }
    tasks = {t["task_id"]: t for t in board["items"] if t["status"] != "cancelled"}
    links = defaultdict(list)
    unread, signals = [], []
    for src in portfolio["inbox"]:
        if not src["is_latest"]:
            continue
        recent = _recent(src.get("linked_at", src["at"]), since)
        if recent:
            unread.append(src["id"])
        draft = Draft.model_validate({k: src[k] for k in ("title", "locator", "text")})
        related = []
        for tid, task in tasks.items():
            direct = tid in src["task_ids"]
            if not related_to(src, tid, task["instrument"]):
                continue
            advice = triage(task["target"], draft)
            links[tid].append({"id": src["id"], "linked": direct, **advice})
            related.append(tid)
        if recent and related:
            signals.append({"id": src["id"], "tasks": related})

    priority, pending, gaps, waiting, changed = [], [], [], [], []
    contexts = {}
    for tid, task in tasks.items():
        context = _baseline(task, books[tid], board["actions"], plans[tid])
        context["materials"] = links[tid]
        key = canonical_instrument(task["instrument"]), task["lot"]
        same_lot = "lot_id" not in task or (
            task["lot_id"] is not None and task["lot_id"] == held.get(key)
        )
        context["held"] = key in held and same_lot
        context["exited"] = key in exited or ("lot_id" in task and not same_lot)
        contexts[tid] = context
        if task["updated"]:
            changed.append(tid)
        if task["has_gap"]:
            gaps.append(tid)
        if task["queue"] == "review" and task["active_alert"]:
            priority.append(tid)
        elif task["queue"] in ("pending", "review") and not task["has_gap"]:
            pending.append(tid)
        elif task["queue"] in ("waiting", "snoozed") or context["waiting_for"]:
            waiting.append(tid)

    # Keep all rule alerts and all gaps visible. Limit only ordinary items.
    priority.sort(key=lambda tid: not contexts[tid]["held"])
    pending.sort(key=lambda tid: (not contexts[tid]["held"], not tasks[tid]["updated"]))
    positions = []
    for p in live:
        symbol = p["instrument"]
        linked = [
            tid
            for tid, t in tasks.items()
            if canonical_instrument(t["instrument"]) == symbol
            and t["lot"] == p["lot"]
            and contexts[tid]["held"]
        ]
        cues = [
            s["id"]
            for s in portfolio["inbox"]
            if s["is_latest"]
            and (
                set(linked).intersection(s["task_ids"])
                if s["task_ids"]
                else symbol in s["instruments"]
            )
        ]
        checks = [tasks[tid] for tid in linked if tasks[tid]["kind"] != "manual"]
        status = (
            "unmonitored"
            if not checks
            else (
                "incomplete"
                if any(
                    t["has_gap"] or t["status"] != "completed" or not t["last_verified"]
                    for t in checks
                )
                else "checked"
            )
        )
        positions.append(
            {
                **p,
                "task_ids": linked,
                "materials": cues,
                "coverage": status,
                "updated": _recent(p["at"], since),
            }
        )
    watched = {canonical_instrument(row["instrument"]) for row in board["coverage"]}
    coverage = list(board["coverage"])
    for symbol in sorted({p["instrument"] for p in live} - watched):
        lots = [p for p in positions if p["instrument"] == symbol]
        status = (
            "unmonitored"
            if all(p["coverage"] == "unmonitored" for p in lots)
            else "checked"
            if all(p["coverage"] == "checked" for p in lots)
            else "incomplete"
        )
        coverage.append(
            {
                "instrument": symbol,
                "status": status,
                "reason": "本人持仓 · 仅统计对应批次的本地规则",
                "task_ids": [tid for p in lots for tid in p["task_ids"]],
            }
        )
    return {
        "coverage": coverage,
        "as_of": board["as_of"],
        "since": since,
        "feed": feed,
        "contexts": contexts,
        "positions": positions,
        "due": due,
        "priority": priority,
        "pending": pending[:3],
        "remaining": pending[3:],
        "gaps": gaps,
        "waiting": waiting,
        "changed": changed,
        "unread": unread,
        "signals": signals,
    }
