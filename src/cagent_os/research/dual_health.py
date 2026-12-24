"""Read-only availability and blind operational probes for the dual workspace."""

from __future__ import annotations

import sqlite3

from fastapi.responses import JSONResponse

from .store import StoreError


def _public_source(state, db):
    targets = state.brief_symbols
    if not targets:
        return "not_connected"
    feeds = [
        status
        for symbol, status in db.execute("SELECT symbol,status FROM brief_feeds")
        if symbol in targets
    ]
    if "failed" in feeds:
        return "failed"
    if len(feeds) < len(targets) or any(s not in {"updated", "quiet"} for s in feeds):
        return "preparing"
    return "ready" if "updated" in feeds else "quiet"


def _status(kind, current, source):
    if kind == "strategy":
        if current["source"] == "demo":
            return "ready"
        if not current["summary"].get("complete"):
            return "not_connected"
        if not any(row["state"] == "triggered" for row in current["latest"]["signals"]):
            return "quiet"
        return "ready"
    if source in ("failed", "preparing"):
        return source
    if any(row["status"] == "incomplete" for row in current["sources"]):
        return "failed"
    if source == "not_connected" and not current["activity"]:
        return source
    return "ready" if current["activity"] else "quiet"


def personal_status(state, owner, report):
    """Derive a member-only view. Do not leak other owners' work or refresh cadence."""
    with state.research_store._access() as db:
        public = _public_source(state, db)
    result = {"sources": {"public": public}}
    for kind in ("strategy", "brief"):
        current = report.get(kind)
        job = report["jobs"].get(kind, {})
        running = (owner, kind) in state.g2_pending
        if job.get("failures"):
            status = "failed"
        elif running or not current:
            status = "preparing"
        else:
            status = _status(kind, current, public)
        result[kind] = {
            "status": status,
            "running": running,
            "available": bool(current),
            "last_success": job.get("last_success"),
            "checked_at": job.get("checked_at"),
            "retry_at": job.get("retry_at"),
        }
    return result


def enable_health(app):
    """Readiness gates the service and its stores, not optional upstream feeds."""
    headers = {"Cache-Control": "no-store"}

    @app.get("/health/live")
    def live():
        return JSONResponse({"live": True}, headers=headers)

    @app.get("/health")
    @app.get("/health/ready")
    def health():
        state = app.state
        members = research = False
        sources = "unknown"
        try:
            members = (
                getattr(state, "members", None) is not None and state.members.ready()
            )
        except (OSError, sqlite3.Error, StoreError):
            members = False
        try:
            if hasattr(state, "research_store"):
                with state.research_store._access() as db:
                    research = bool(
                        db.execute(
                            "SELECT 1 FROM workspace WHERE workspace_id=?",
                            (state.research_store.workspace_id,),
                        ).fetchone()
                    )
                    sources = _public_source(state, db)
        except (OSError, sqlite3.Error, StoreError):
            research = False
        ready = bool(
            members and research and hasattr(state, "g2") and hasattr(state, "ledger")
        )
        return JSONResponse(
            {
                "live": True,
                "ready": ready,
                "members": "ok" if members else "unavailable",
                "research": "ok" if research else "unavailable",
                "sources": sources,
            },
            status_code=200 if ready else 503,
            headers=headers,
        )
