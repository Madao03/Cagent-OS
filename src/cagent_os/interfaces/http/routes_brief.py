"""Opt-in integration with the local workbench. Only the dedicated issuer reader has egress."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles

from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.active_brief import BriefStore, Monitor, ResponseAction
from cagent_os.research.brief_worker import fetch_public, model_mailbox
from cagent_os.research.portfolio import canonical_instrument
from cagent_os.research.store import Conflict, StoreError

from . import research_responses as out

logger = logging.getLogger(__name__)


def enable_brief(app: FastAPI, *, symbols, collector, interval, receipts):
    assets = Path(__file__).with_name("static") / "brief"
    app.mount("/brief-assets", StaticFiles(directory=assets), name="brief-assets")
    app.state.brief_enabled = True

    def clock():
        current = getattr(app.state, "dual_clock", None)
        return current() if current else datetime.now(UTC)

    @asynccontextmanager
    async def lifespan(active):
        stop, wake = asyncio.Event(), asyncio.Event()
        members = getattr(active.state, "members", None)
        store = BriefStore(
            active.state.research_store,
            () if members is not None else receipts or (),
            members=members,
        )
        active.state.brief = store
        active.state.brief_wake = wake
        active.state.brief_last_poll = {}
        for symbol in symbols:
            store.register(symbol)
        if members is None:
            store.apply_receipts()

        def guarded_fetch(symbol, cursor):
            if stop.is_set():
                raise ConnectionError("服务正在停止")
            return (collector or fetch_public)(symbol, cursor)

        async def cycle():
            while not stop.is_set():
                wake.clear()
                for symbol in symbols:
                    if stop.is_set():
                        break
                    try:
                        await asyncio.to_thread(
                            store.check, symbol, guarded_fetch, clock
                        )
                    except Exception as exc:
                        if members is None:
                            logger.exception(
                                "Brief worker failed for configured public source %s",
                                symbol,
                            )
                        else:
                            logger.warning(
                                "Public filing check failed (%s)", type(exc).__name__
                            )
                        store.fail(symbol, "本轮检查中断，保留最近成功结果")
                try:
                    await asyncio.wait_for(wake.wait(), timeout=interval)
                except TimeoutError:
                    continue

        async def handoff():
            while not stop.is_set():
                try:
                    await asyncio.to_thread(model_mailbox, store)
                except (OSError, ValueError, StoreError):
                    logger.warning("未能处理本地模型回执，原文与规则结果仍可用")
                try:
                    await asyncio.wait_for(stop.wait(), timeout=5)
                except TimeoutError:
                    continue

        task = asyncio.create_task(cycle())
        bridge = (
            asyncio.create_task(handoff())
            if members is None and receipts is None
            else None
        )
        try:
            yield
        finally:
            stop.set()
            wake.set()
            await task
            if bridge:
                await bridge
            del active.state.brief_wake
            del active.state.brief_last_poll
            del active.state.brief

    router = APIRouter(prefix="/api/v2/research/brief", lifespan=lifespan)

    @router.get(
        "/document/{doc_id}",
        response_model=out.Filing,
        response_model_exclude_unset=True,
    )
    def document(doc_id: int, request: Request, owner: str = Depends(principal)):
        return request.app.state.brief.document(doc_id)

    @router.post(
        "/monitor", response_model=out.MonitorReceipt, response_model_exclude_unset=True
    )
    def monitor(body: Monitor, request: Request, owner: str = Depends(principal)):
        if body.symbol not in symbols:
            raise Conflict("请先通过启动参数配置这个公开发行人")
        store = request.app.state.brief
        now = clock()
        store.bind(owner, body, now)
        store.reindex(owner, body.task_id, now)
        return {"task_id": body.task_id}

    @router.post(
        "/act", response_model=out.BriefAction, response_model_exclude_unset=True
    )
    def act(body: ResponseAction, request: Request, owner: str = Depends(principal)):
        return request.app.state.brief.act(owner, body, clock())

    @router.post(
        "/poll", response_model=out.PollReceipt, response_model_exclude_unset=True
    )
    async def poll(request: Request, owner: str = Depends(principal)):
        # Only host-configured public symbols ever reach the child. No HTTP URL or plan allowed.
        now = asyncio.get_running_loop().time()
        invited = hasattr(request.app.state, "members")
        if invited and not symbols:
            raise HTTPException(409, "离线模式未配置公开来源")
        # Do not disclose another member's manual activity through a shared cooldown.
        last_poll = request.app.state.brief_last_poll
        key = owner if invited else None
        if now - last_poll.get(key, -60) < 60:
            raise HTTPException(429, "一分钟内已请求过检查，请稍后刷新")
        last_poll[key] = now
        request.app.state.brief_wake.set()
        return {"queued": True}

    app.state.brief_symbols = symbols
    app.include_router(router)


def _coverage(checks):
    if all(c == "checked" for c in checks):
        return "checked"
    if all(c == "unmonitored" for c in checks):
        return "unmonitored"
    return "incomplete"


def _project_coverage(board, day, plans, feeds):
    """Merge registered checks per bound lot, then roll up all lots for the instrument."""
    by_instrument = defaultdict(list)
    by_lot = defaultdict(list)
    for plan in plans:
        if plan["active"]:
            symbol = plan["instrument"]
            by_instrument[symbol].append(plan)
            if plan["lot_id"] is not None:
                by_lot[symbol, plan["lot"], plan["lot_id"]].append(plan["coverage"])
    positions = defaultdict(list)
    for pos in day["positions"]:
        symbol = pos["instrument"]
        checks = by_lot.get((symbol, pos["lot"], pos["lot_id"]))
        if checks:
            local = pos["coverage"]
            pos["coverage"] = _coverage(
                checks if local == "unmonitored" else [*checks, local]
            )
        positions[symbol].append(pos["coverage"])

    # A watchlist row has its own local rules. A position-only row is an old
    # aggregate and must be recomputed after the per-lot public checks above.
    watched = {canonical_instrument(r["instrument"]) for r in board["coverage"]}
    covered = {canonical_instrument(r["instrument"]) for r in day["coverage"]}
    for symbol in sorted(by_instrument.keys() - covered):
        day["coverage"].append({"instrument": symbol, "status": "unmonitored"})
    for row in day["coverage"]:
        symbol = canonical_instrument(row["instrument"])
        linked = by_instrument.get(symbol)
        if not linked:
            continue
        checks = [p["coverage"] for p in linked] + positions[symbol]
        if symbol in watched and row["status"] != "unmonitored":
            checks.append(row["status"])
        row["status"] = _coverage(checks)
        row["reason"] = "仅覆盖已指定的公告与本地规则，未检查其他新闻或实时行情。"
        if "unmonitored" in positions[symbol]:
            row["reason"] = "部分持仓批次未配置监控。" + row["reason"]
        row["last_check"] = max(
            [feeds[p["symbol"]]["attempted"] or "" for p in linked if p["subscribed"]]
            + [row.get("last_check") or ""]
        )
    board["coverage"] = day["coverage"]


def project_brief(board, day, summary, symbols):
    """Keep explicit desk work separate from public edition-level decisions."""
    plans = {p["task_id"]: p for p in summary["plans"]}
    # Only the default manual review duplicates the monitored task. A local
    # disposition (including an expired snooze) has its own scope and deadline.
    placeholders = {
        t["task_id"]
        for t in board["items"]
        if t["kind"] == "manual"
        and t["task_id"] in plans
        and t["queue"] == "review"
        and not (t["disposition"] or t["has_gap"] or t["active_alert"])
    }
    summary["local_tasks"] = [
        t["task_id"]
        for t in board["items"]
        if t["task_id"] in plans
        and t["task_id"] not in placeholders
        and t["disposition"]
    ]
    summary["feeds"] = [s for s in summary["feeds"] if s["symbol"] in symbols]
    feeds = {s["symbol"]: s for s in summary["feeds"]}
    for symbol in sorted({p["symbol"] for p in plans.values()} - set(symbols)):
        summary["feeds"].append(
            {
                "symbol": symbol,
                "status": "disabled",
                "last_ok": None,
                "reason": "本次启动未指定该发行人，保留历史供查阅",
            }
        )
    summary["symbols"] = symbols
    rest = [tid for tid in day["pending"] + day["remaining"] if tid not in placeholders]
    day["pending"], day["remaining"] = rest[:3], rest[3:]
    since = board.get("checkpoint")
    for item in summary["items"]:
        item["new"] = not since or datetime.fromisoformat(
            item["at"]
        ) > datetime.fromisoformat(since)
    # Show the state of the *specific* SEC check, never global "all checked".
    for p in plans.values():
        feed = feeds.get(p["symbol"])
        p["subscribed"] = bool(feed)
        p["coverage"] = (
            "unmonitored"
            if not p["active"] or not feed
            else "checked"
            if feed["status"] in ("updated", "quiet")
            else "incomplete"
        )
    for t in board["items"]:
        tid = t["task_id"]
        if tid not in placeholders:
            continue
        related = [
            x
            for x in summary["items"]
            if x["task_id"] == tid and x["status"] != "superseded"
        ]
        statuses = {x["status"] for x in related}
        if not plans[tid]["active"]:
            queue = "quiet"
        elif statuses.intersection({"review", "due"}):
            queue = "review"
        elif "gap" in statuses:
            queue = "gap"
        elif "waiting" in statuses:
            queue = "snoozed"
        elif day["contexts"][tid].get("card_wait"):
            queue = "waiting"
        elif statuses.intersection({"confirmed", "revised"}):
            queue = "confirmed"
        else:
            queue = "waiting" if plans[tid]["coverage"] != "checked" else "quiet"
        if day["contexts"][tid].get("card_wait") and tid not in day["waiting"]:
            day["waiting"].append(tid)
        board["counts"][t["queue"]] -= 1
        board["counts"][queue] += 1
        if queue == "snoozed":
            t["disposition"] = min(
                (x["actions"][0] for x in related if x["status"] == "waiting"),
                key=lambda x: x["until"],
            )
        t.update(queue=queue, has_gap="gap" in statuses)
    _project_coverage(board, day, plans.values(), feeds)
    board["counts"]["unchecked"] = sum(
        row["status"] != "checked" for row in day["coverage"]
    )
    board["counts"]["gaps"] = sum(
        t["has_gap"] for t in board["items"] if t["status"] != "cancelled"
    )
    summary["new_docs"] = sum(
        not since
        or datetime.fromisoformat(d["received_at"]) > datetime.fromisoformat(since)
        for d in summary["documents"]
    )
    board["counts"]["changed"] += summary["new_docs"]
    day["brief"] = summary
