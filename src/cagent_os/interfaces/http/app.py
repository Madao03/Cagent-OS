"""FastAPI application factory for CagentOS — stage 0."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from uuid import uuid4

# Load .env file at import time so all `os.environ.get(...)` calls in
# settings/jwt/auth see the values. python-dotenv is already a dependency.
try:
    from dotenv import load_dotenv
    # Search for .env in the current working dir and up to 3 parent dirs
    _env_path = Path.cwd() / ".env"
    if not _env_path.exists():
        for parent in Path.cwd().parents[:3]:
            candidate = parent / ".env"
            if candidate.exists():
                _env_path = candidate
                break
    if _env_path.exists():
        load_dotenv(_env_path)
        logger_env = logging.getLogger(__name__)
        logger_env.info("Loaded .env from %s", _env_path)
except ImportError:
    # python-dotenv not installed — env vars must be set manually
    pass

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from cagent_os.agents.run_engine import AgentRuntime
from cagent_os.conversations.repository import InMemoryConversationRepository
from cagent_os.conversations.service import ConversationService
from cagent_os.conversations.sqlite_store import SqliteConversationRepository
from cagent_os.config.paths import resolve_project_root
from cagent_os.config import get_settings
from cagent_os.config.cost_tracker import CostTracker
from cagent_os.data_layer import DataLayer
from cagent_os.auth import InvitationCodeStore, UserStore
from cagent_os.data_layer.adapters.fred_adapter import FredAdapter
from cagent_os.data_layer.adapters.yfinance_adapter import YFinanceAdapter
from cagent_os.interfaces.http.routes_auth import build_auth_router
from cagent_os.interfaces.http.routes_runs import build_runs_router
from cagent_os.llm.factory import create_backend
from cagent_os.mcp_client.session import MCPSessionManager
from cagent_os.plugins import ToolDispatcher, ToolRegistry
from cagent_os.plugins.financial.plugin import FinancialPlugin
from cagent_os.plugins.financial.toolkit import build_financial_toolkit
from cagent_os.plugins.read.plugin import ReadPlugin
from cagent_os.plugins.skills.plugin import SkillsPlugin
from cagent_os.plugins.web.plugin import WebPlugin
from cagent_os.shared.errors import ConversationOwnershipError
from cagent_os.shared.logging_utils import build_log_extra, configure_logging, format_log_context
from cagent_os.user_skills import FilesystemUserSkillStore, UserSkillService

import json as _json
import asyncio as _asyncio
import threading as _threading
from datetime import datetime as _datetime, timezone as _timezone

logger = logging.getLogger(__name__)

# ── Cron scheduler state ──────────────────────────────────────────────
_cron_task: _asyncio.Task | None = None
_cron_stop_event = _threading.Event()


def _load_mcp_config(settings) -> list[dict]:
    """Load MCP server configurations from the JSON config file."""
    config_path = Path(settings.mcp_servers_config)
    if not config_path.exists():
        logger.warning("%s not found — MCP disabled", config_path)
        return []
    with open(config_path) as f:
        data = _json.load(f)
    return data.get("servers", [])


def _mount_local_research(app: FastAPI) -> None:
    from cagent_os.interfaces.http.routes_research import mount_research

    root = os.environ.get("CAGENT_RESEARCH_ROOT")
    workspace = os.environ.get("CAGENT_RESEARCH_WORKSPACE")
    if not root or not workspace:
        raise RuntimeError("Both CAGENT_RESEARCH_ROOT and CAGENT_RESEARCH_WORKSPACE are required")
    mount_research(app, workspace=(Path(root), workspace))


def create_app() -> FastAPI:
    # Explicitly isolated candidate. Do not initialize the site backend, jobs
    # or existing user stores in this mode.
    if dual_root := os.environ.get("CAGENT_DUAL_ROOT"):
        from cagent_os.research.dual import create_dual_app

        return create_dual_app(Path(dual_root))

    # Isolated local API: no legacy accounts, jobs, knowledge base or model backends.
    if os.environ.get("CAGENT_RESEARCH_ONLY") == "1":
        app = FastAPI(title="CagentOS Local Research", docs_url=None, redoc_url=None)
        _mount_local_research(app)
        return app

    settings = get_settings()
    configure_logging(debug=settings.debug)

    llm_backend = create_backend(settings)

    _project_root = resolve_project_root()

    # BYOK: per-user LLM key store + backend registry
    from cagent_os.auth.user_llm_key_store import UserLLMKeyStore
    from cagent_os.llm.backend_registry import BackendRegistry
    user_llm_key_store = UserLLMKeyStore(_project_root / "data" / "user_llm_keys.db")
    backend_registry = BackendRegistry(
        default_backend=llm_backend,
        key_store=user_llm_key_store,
        settings=settings,
    )
    logger.info("Project root resolved: %s", _project_root)

    # Phase 4c+: Persistent conversation storage.
    # Previously: InMemoryConversationRepository (lost on restart).
    # Now: SQLite at data/conversations.db with WAL mode for concurrent reads.
    # This is a prerequisite for multi-user isolation and for conversation
    # history surviving restarts.
    _conv_db_path = _project_root / "data" / "conversations.db"
    _conv_db_path.parent.mkdir(parents=True, exist_ok=True)
    conversation_repository = SqliteConversationRepository(str(_conv_db_path))
    conversation_service = ConversationService(repository=conversation_repository)
    logger.info("Conversation storage: SQLite at %s", _conv_db_path)

    # Phase 4c+ multi-user: user accounts (separate SQLite DB for clean
    # separation and easier future migration to PostgreSQL).
    _users_db_path = _project_root / "data" / "users.db"
    user_store = UserStore(str(_users_db_path))
    logger.info("User accounts storage: SQLite at %s", _users_db_path)

    # Invitation codes (内测 mode) — stored alongside users.db
    _invitations_db_path = _project_root / "data" / "invitation_codes.db"
    invitation_store = InvitationCodeStore(str(_invitations_db_path))
    logger.info("Invitation codes storage: SQLite at %s", _invitations_db_path)

    # Phase A: Memory store (Hermes-style agent_notes + user_profile, plus
    # legacy user_facts/investment_theses). Injected into AgentRuntime so
    # the LLM gets memory injected into its system prompt every turn.
    _memory_db_path = _project_root / "data" / "memory.db"
    from cagent_os.memory.sqlite_store import SqliteMemoryStore
    memory_store = SqliteMemoryStore(str(_memory_db_path))
    logger.info("Memory storage: SQLite at %s", _memory_db_path)

    skills_data_dir = (_project_root / settings.skills_data_dir).resolve()
    shared_skills_dir = (_project_root / settings.shared_skills_dir).resolve() if settings.shared_skills_dir else None
    user_skill_service = UserSkillService(
        FilesystemUserSkillStore(skills_data_dir, shared_skills_dir=shared_skills_dir)
    )

    # MCP session manager (fin-skill + jin10)
    mcp_servers = _load_mcp_config(settings)
    mcp_manager = MCPSessionManager(mcp_servers) if mcp_servers else None

    # Data layer with cross-validation
    data_layer = DataLayer()
    # ── Financial data (free, no API key) ──
    data_layer.register_source(YFinanceAdapter())
    from cagent_os.data_layer.adapters.edgar_adapter import EdgardAdapter
    data_layer.register_source(EdgardAdapter())
    # ── MCP-based (requires MCP session) ──
    if mcp_manager is not None:
        from cagent_os.data_layer.adapters.fin_skill_adapter import FinSkillAdapter
        data_layer.register_source(FinSkillAdapter(mcp_manager))
    # ── Macro (requires API key) ──
    if settings.fred_api_key:
        data_layer.register_source(FredAdapter(api_key=settings.fred_api_key))
    # ── Crypto (all free, no API key) ──
    from cagent_os.data_layer.adapters.coinmetrics_adapter import CoinMetricsAdapter
    data_layer.register_source(CoinMetricsAdapter())
    from cagent_os.data_layer.adapters.binance_derivatives_adapter import BinanceDerivativesAdapter
    data_layer.register_source(BinanceDerivativesAdapter())
    from cagent_os.data_layer.adapters.defillama_adapter import DefiLlamaAdapter
    data_layer.register_source(DefiLlamaAdapter())
    from cagent_os.data_layer.adapters.fear_greed_adapter import FearGreedAdapter
    data_layer.register_source(FearGreedAdapter())
    # ── A-share (akshare → Sina, free, no API key) ──
    try:
        from cagent_os.data_layer.adapters.akshare_financials_adapter import AkshareFinancialsAdapter
        data_layer.register_source(AkshareFinancialsAdapter())
    except Exception as exc:
        logger.warning("A-share financials adapter not available: %s", exc)
    try:
        from cagent_os.data_layer.adapters.akshare_stock_adapter import AkshareStockAdapter
        data_layer.register_source(AkshareStockAdapter())
    except Exception as exc:
        logger.warning("A-share stock adapter not available: %s", exc)
    try:
        from cagent_os.data_layer.adapters.akshare_futures_adapter import AkshareFuturesAdapter
        data_layer.register_source(AkshareFuturesAdapter())
    except Exception as exc:
        logger.warning("A-share futures adapter not available: %s", exc)

    # Toolkit with MCP bridge
    toolkit = build_financial_toolkit(settings=settings, mcp_session_manager=mcp_manager)

    # RAG service
    rag_service = None
    try:
        from cagent_os.rag.rag_service import RAGService
        rag_service = RAGService(knowledge_dir="knowledge", chroma_path="data/vectors",
                                  api_key=settings.siliconflow_api_key)
        logger.info("RAG service initialized: %d chunks", rag_service.chunk_count)
    except Exception as exc:
        logger.warning("RAG service not available: %s", exc)

    registry = ToolRegistry()
    registry.register_plugin(FinancialPlugin(settings=settings, toolkit=toolkit, data_layer=data_layer, rag_service=rag_service))
    registry.register_plugin(WebPlugin(settings=settings))
    registry.register_plugin(ReadPlugin(settings=settings))
    # ★ Enable write.file for content triage / knowledge persistence
    from cagent_os.plugins.write.plugin import WritePlugin
    registry.register_plugin(WritePlugin(settings=settings))
    # Phase A: memory tools — let LLM read/write user's markdown memory
    from cagent_os.plugins.memory.plugin import MemoryPlugin
    registry.register_plugin(MemoryPlugin(memory_store))
    registry.register_plugin(
        SkillsPlugin(
            user_skill_service=user_skill_service,
            skills_data_dir=skills_data_dir,
            shared_skills_dir=shared_skills_dir,
        )
    )
    from cagent_os.plugins.crypto.plugin import CryptoPlugin
    registry.register_plugin(CryptoPlugin())
    from cagent_os.plugins.opennews import register_opennews
    register_opennews(registry)
    executor = ToolDispatcher(registry=registry)

    run_engine = AgentRuntime(
        conversation_service=conversation_service,
        event_store=conversation_repository,
        llm_backend=llm_backend,
        capability_executor=executor,
        settings=settings,
        memory_api=memory_store,
        cost_tracker=CostTracker(db_path=str(_project_root / "data" / "cost_tracker.db")),
    )

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="CagentOS — stage 0",
    )

    # Initialize rate limiter (PIN brute-force protection on auth endpoints)
    from cagent_os.interfaces.http.rate_limiter import init_limiter
    init_limiter(app)

    @app.on_event("startup")
    async def _open_memory_store():
        """Open the async SQLite connection for memory_store."""
        await memory_store.open()

    @app.on_event("shutdown")
    async def _close_memory_store():
        await memory_store.close()

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request_id = request.headers.get("X-Request-Id") or str(uuid4())
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        return response

    # ★ Slow request detection (advisor recommendation)
    @app.middleware("http")
    async def slow_request_detector(request: Request, call_next):
        import time as _timing_mod
        t = _timing_mod.perf_counter()
        response = await call_next(request)
        dur = _timing_mod.perf_counter() - t
        if dur > 1.0:
            logger.warning(
                "SLOW REQUEST %s %s %.2fs", request.method, request.url.path, dur
            )
        return response

    @app.exception_handler(KeyError)
    def handle_key_error(request: Request, exc: KeyError) -> JSONResponse:
        detail = exc.args[0] if exc.args else "resource not found"
        return JSONResponse(status_code=404, content={"detail": str(detail)})

    @app.exception_handler(ConversationOwnershipError)
    def handle_conversation_ownership_error(request: Request, exc: ConversationOwnershipError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    @app.get("/health")
    def health_check() -> dict:
        return {"status": "healthy"}

    # ── Data source status (stale-while-revalidate) ───
    _ds_cache: dict | None = None
    _ds_cache_ts: float = 0.0
    _ds_cache_ttl: float = 60.0  # cache valid for 60s
    _ds_refreshing: bool = False  # prevent concurrent refreshes
    import time as _time_module
    import asyncio as _ds_asyncio

    async def _refresh_ds_cache_background() -> None:
        """Refresh cache in background — never blocks the request."""
        nonlocal _ds_cache, _ds_cache_ts, _ds_refreshing
        if _ds_refreshing:
            return
        _ds_refreshing = True
        try:
            extra_sources = dict(registry.status_sources)
            if mcp_manager:
                # Adapters with a dedicated health probe already represent their MCP server.
                covered = {getattr(data_layer.get_adapter(name), "server_name", None)
                           for name in data_layer.adapter_names}
                for source in mcp_manager.status_sources():
                    if source.name not in covered and source.name not in data_layer.adapter_names:
                        extra_sources.setdefault(source.name, source)
            results = await data_layer.health_check_all(extra_sources.values())
            sources = []
            for name, h in results.items():
                provider = extra_sources.get(name) or data_layer.get_adapter(name)
                sources.append({
                    "name": name,
                    "display_name": provider.display_name or name,
                    "available": h.available,
                    "latency_ms": round(h.latency_ms, 1) if h.latency_ms else None,
                    "error": h.error_message,
                })
            _ds_cache = {"sources": sources, "total": len(sources),
                         "available": sum(1 for s in sources if s["available"])}
            _ds_cache_ts = _time_module.time()
        except Exception as exc:
            logger.warning("Background DS refresh failed: %s", exc)
        finally:
            _ds_refreshing = False

    def _get_ds_cached_or_refresh() -> dict:
        """Return cached data immediately; trigger background refresh if stale."""
        now = _time_module.time()
        if _ds_cache is None or (now - _ds_cache_ts) > _ds_cache_ttl:
            # Trigger background refresh (non-blocking)
            _ds_asyncio.ensure_future(_refresh_ds_cache_background())
        # Return whatever we have (even if stale), or a loading placeholder
        if _ds_cache is not None:
            return _ds_cache
        return {"sources": [], "total": 0, "available": 0, "loading": True}

    @app.get("/api/v1/data-sources")
    async def list_data_sources() -> dict:
        """Return health status for all registered data adapters (cached, instant)."""
        return _get_ds_cached_or_refresh()

    # ── Phase 4b: Cron scheduler ──────────────────────────────────────
    @app.on_event("startup")
    async def _startup_cron() -> None:
        """Start the daily cron scheduler on HTTP server startup."""
        global _cron_task
        _cron_stop_event.clear()
        _cron_task = _asyncio.create_task(_cron_loop())
        logger.info("Cron scheduler started (daily 8:00 AM)")

    @app.on_event("shutdown")
    async def _shutdown_cron() -> None:
        """Stop the cron scheduler on HTTP server shutdown."""
        global _cron_task
        _cron_stop_event.set()
        if _cron_task is not None:
            _cron_task.cancel()
            try:
                await _cron_task
            except _asyncio.CancelledError:
                pass
        logger.info("Cron scheduler stopped")

    async def _cron_loop() -> None:
        """Background loop: check every 60s if it's 8:00 AM local time, then run daily reports."""
        last_run_date: str = ""
        while not _cron_stop_event.is_set():
            try:
                now = _datetime.now()
                today_str = now.strftime("%Y-%m-%d")
                # Run at 8:00 AM local time, once per day
                if now.hour == 8 and today_str != last_run_date:
                    logger.info("Cron: triggering daily reports at %s", now.isoformat())
                    try:
                        from cagent_os.multi_agent.cron_agent import CronAgent
                        agent = CronAgent()
                        results = await agent.run_all_daily()
                        for r in results:
                            if r.error:
                                logger.error("Cron daily failed: %s — %s", r.name, r.error)
                            else:
                                logger.info("Cron daily OK: %s → %s", r.name, r.output_path)
                        last_run_date = today_str
                    except Exception as exc:
                        logger.error("Cron daily run failed: %s", exc)
                # Sleep in 30-second increments so shutdown is responsive
                for _ in range(2):
                    if _cron_stop_event.is_set():
                        break
                    await _asyncio.sleep(30)
            except _asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Cron loop error — will retry in 60s")
                await _asyncio.sleep(60)

    # Phase 4c: Web UI — serve static files.
    # Layout (see cagentos-frontend/ source):
    #   static/
    #     pages/chat.html    ← chat page (referenced as ../assets/...)
    #     pages/brief.html   ← daily brief page
    #     pages/knowledge.html ← knowledge base search page
    #     assets/icons/...   ← SVG icons
    #     legacy.html        ← pre-Phase-4c single-file UI (kept for comparison)
    #
    # URL strategy:
    #   GET /          → redirect to /static/pages/chat.html (so HTML's
    #                    relative ../assets/ paths resolve to /static/assets/)
    #   GET /brief     → redirect to /static/pages/brief.html
    #   GET /knowledge → redirect to /static/pages/knowledge.html
    #   GET /legacy    → serve old single-file UI
    #   GET /static/*  → serve everything under static/
    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.exists():
        # Keep the same relative theme links usable at / and /static/pages/landing.html.
        app.mount("/paper", StaticFiles(directory=static_dir / "paper"), name="landing-paper")

        @app.get("/")
        async def serve_root():
            landing = static_dir / "pages" / "landing.html"
            if landing.exists():
                return FileResponse(str(landing))
            if (static_dir / "pages" / "chat.html").exists():
                return RedirectResponse(url="/static/pages/chat.html")
            return JSONResponse({"detail": "no UI installed"}, status_code=404)

        @app.get("/chat")
        async def serve_chat():
            if (static_dir / "pages" / "chat.html").exists():
                return RedirectResponse(url="/static/pages/chat.html")
            return RedirectResponse(url="/")

        @app.get("/brief")
        async def serve_brief():
            if (static_dir / "pages" / "brief.html").exists():
                return RedirectResponse(url="/static/pages/brief.html")
            return RedirectResponse(url="/")

        @app.get("/knowledge")
        async def serve_knowledge():
            if (static_dir / "pages" / "knowledge.html").exists():
                return RedirectResponse(url="/static/pages/knowledge.html")
            return RedirectResponse(url="/")

        @app.get("/welcome")
        async def serve_welcome():
            p = static_dir / "pages" / "welcome.html"
            if p.exists():
                return FileResponse(str(p))
            return RedirectResponse(url="/")

        @app.get("/onboard")
        async def serve_onboard():
            p = static_dir / "pages" / "onboard.html"
            if p.exists():
                return FileResponse(str(p))
            return RedirectResponse(url="/")

        @app.get("/login")
        async def serve_login():
            login_page = static_dir / "pages" / "login.html"
            if login_page.exists():
                return FileResponse(str(login_page))
            return RedirectResponse(url="/")

        @app.get("/about")
        async def serve_about():
            p = static_dir / "pages" / "about.html"
            if p.exists():
                return FileResponse(str(p))
            return RedirectResponse(url="/")

        @app.get("/roadmap")
        async def serve_roadmap():
            p = static_dir / "pages" / "roadmap.html"
            if p.exists():
                return FileResponse(str(p))
            return RedirectResponse(url="/")

        @app.get("/feedback")
        async def serve_feedback():
            p = static_dir / "pages" / "feedback.html"
            if p.exists():
                return FileResponse(str(p))
            return RedirectResponse(url="/")

        # React SPA — serves any /app/* route from static/react/index.html
        react_index = static_dir / "react" / "index.html"

        @app.get("/app/{rest:path}")
        async def serve_react(rest: str = ""):
            if react_index.exists():
                return FileResponse(str(react_index))
            return JSONResponse(
                {"detail": "React app not built. Run: cd frontend && npm install && npm run build"},
                status_code=503,
            )

        @app.get("/legacy")
        async def serve_legacy():
            p = static_dir / "legacy.html"
            if p.exists():
                return FileResponse(str(p))
            return JSONResponse({"detail": "legacy UI not found"}, status_code=404)

        # Serve the entire static/ tree at /static/* so HTML can reference
        # icons via absolute paths like /static/assets/icons/agent.svg,
        # or via relative ../assets/... from /static/pages/*.html.
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    app.include_router(
        build_runs_router(
            run_engine=run_engine,
            conversation_service=conversation_service,
            user_skill_service=user_skill_service,
            cost_tracker=run_engine._cost_tracker if hasattr(run_engine, '_cost_tracker') else None,
            backend_registry=backend_registry,
        )
    )

    # Phase 4c: RAG (knowledge base) HTTP endpoints
    from cagent_os.interfaces.http.routes_rag import build_rag_router
    app.include_router(build_rag_router(rag_service))

    # Demo endpoint (no-auth, IP-limited, for landing page)
    from cagent_os.interfaces.http.routes_demo import build_demo_router
    app.include_router(
        build_demo_router(
            run_engine=run_engine,
            conversation_service=conversation_service,
            user_skill_service=user_skill_service,
        )
    )

    # BYOK: LLM key management
    from cagent_os.interfaces.http.routes_llm_keys import build_llm_keys_router
    app.include_router(build_llm_keys_router(user_llm_key_store, backend_registry))

    # Phase 4c: Knowledge triage + article browsing
    from cagent_os.interfaces.http.routes_knowledge import build_knowledge_router
    _knowledge_dir = _project_root / "knowledge"
    app.include_router(build_knowledge_router(_knowledge_dir))

    # Serve knowledge/ images so article markdown can reference them.
    # Custom endpoint under /knowledge-static/ (NOT /static/ because
    # /static/ is mounted by StaticFiles above which intercepts all sub-paths).
    # URL pattern: /knowledge-static/00_Inbox/<article>/images/img_0.png
    if _knowledge_dir.exists():

        @app.get("/knowledge-static/{file_path:path}")
        async def serve_knowledge_file(file_path: str):
            """Serve any file under knowledge/ (images, articles, etc)."""
            full = _knowledge_dir / file_path
            # Security: prevent path traversal
            try:
                full.resolve().relative_to(_knowledge_dir.resolve())
            except ValueError:
                from fastapi import HTTPException
                raise HTTPException(status_code=400, detail="Invalid path")
            if not full.exists() or not full.is_file():
                from fastapi import HTTPException
                raise HTTPException(status_code=404, detail=f"Not found: {file_path}")
            return FileResponse(str(full))

    # Phase 4c+: Conversation listing + event replay
    from cagent_os.interfaces.http.routes_conversations import build_conversations_router
    app.include_router(build_conversations_router(conversation_repository))

    # Phase 4c+: Auth (register / login / me / invitations)
    app.include_router(build_auth_router(user_store, invitation_store))

    # Phase A: Memory management (agent_notes + user_profile)
    from cagent_os.interfaces.http.routes_memory import build_memory_router
    app.include_router(build_memory_router(memory_store))

    # Phase 4c+: User profile (investment focus, free text)
    from cagent_os.interfaces.http.routes_profile import build_profile_router
    profiles_dir = _project_root / "data" / "profiles"
    app.include_router(build_profile_router(profiles_dir))

    # Phase 4c+: cost tracking status
    from cagent_os.interfaces.http.routes_cost import build_cost_router
    _cost_tracker = run_engine._cost_tracker if hasattr(run_engine, '_cost_tracker') else None
    if _cost_tracker is not None:
        app.include_router(build_cost_router(_cost_tracker))

    # Roadmap page API (public read, admin write)
    from cagent_os.interfaces.http.routes_roadmap import build_roadmap_router
    app.include_router(build_roadmap_router(_project_root / "data" / "roadmap.db"))

    # Feedback page API (user submit, admin manage)
    from cagent_os.interfaces.http.routes_feedback import build_feedback_router
    app.include_router(build_feedback_router(_project_root / "data" / "feedback.db"))

    # Opinion bank + message feedback API (user private + admin telemetry)
    from cagent_os.interfaces.http.routes_opinions import build_opinions_router
    app.include_router(build_opinions_router(_project_root / "data" / "opinions.db"))

    # Existing servers stay unchanged unless a research workspace is configured.
    if os.environ.get("CAGENT_RESEARCH_ROOT") or os.environ.get("CAGENT_RESEARCH_WORKSPACE"):
        _mount_local_research(app)

    return app


def main() -> None:
    """Start the HTTP service via the installed cagent-os-server command."""
    import uvicorn

    settings = get_settings()
    uvicorn.run(create_app(), host=settings.api_host, port=settings.api_port)
