"""AutoResume FastAPI application entry point, lifespan hooks, CORS, health, and SPA serving."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import (
    analytics,
    applications,
    boss,
    browser_control,
    campaigns,
    chat,
    dev,
    jobs,
    profile,
    resumes,
    settings as settings_router,
    tasks,
    ws,
)
from app.api.deps import AppContainer, build_container, get_container
from app.config import Settings, get_settings
from app.db.init_db import init_db, load_all_settings
from app.db.models import AgentTask, Application, BossConversation, JobLead, Resume
from app.db.session import dispose_engine, get_session, get_session_factory, init_session_factory
from app.llm.budget_guard import BudgetExceededError, BudgetGuard
from app.scheduler.jobs import SchedulerManager
from app.services.boss_policy import current_grant, grant_matches
from sqlalchemy.orm.exc import StaleDataError

logger = logging.getLogger(__name__)


def _build_scheduler_callbacks(container: AppContainer) -> SchedulerManager:
    async def _scheduled_boss_scan() -> None:
        factory = get_session_factory()
        async with factory() as session:
            cfg_map = await load_all_settings(session)
            grant = await current_grant(session)
            if not grant or not grant_matches(grant) or cfg_map.get("boss_auto_sync_enabled") is not True:
                if container.boss_sync.watch.target:
                    await container.boss_sync.watch.stop(container)
                return
            if container.campaign_orchestrator.running_campaign_ids():
                return
            browser_ctrl = getattr(container, "browser_control", None)
            if browser_ctrl is not None and getattr(browser_ctrl, "status", "idle") != "idle":
                return
            await container.boss_sync.run_sync(session, container, source="scheduler")

    async def _scheduled_boss_tick() -> None:
        await container.campaign_orchestrator.tick(container)

    return SchedulerManager(on_boss_scan=_scheduled_boss_scan, on_boss_tick=_scheduled_boss_tick)


def create_app(
    *,
    settings_override: Settings | None = None,
    database_url: str | None = None,
    enable_scheduler: bool | None = None,
    container_override: AppContainer | None = None,
) -> FastAPI:
    """Create and configure the AutoResume FastAPI application."""
    cfg = settings_override or get_settings()
    sched_enabled = cfg.enable_scheduler if enable_scheduler is None else enable_scheduler

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if database_url:
            init_session_factory(database_url)
        await init_db()

        container: AppContainer = container_override or build_container()
        container.scheduler = _build_scheduler_callbacks(container)
        app.state.container = container
        app.state.allowed_origins = cfg.cors_origins

        factory = get_session_factory()
        async with factory() as session:
            merged = await load_all_settings(session)
            container.gateway.apply_workbench_settings(merged)
            container.notifier.set_enabled(
                "windows_toast", bool(merged.get("windows_toast_enabled", True))
            )
            if sched_enabled:
                container.boss_sync.watch.enabled = True
                container.scheduler.start(merged)
                container.boss_sync.start_recovery(container)

        yield

        container.scheduler.shutdown()
        await container.cu_agent.shutdown()
        await container.boss_sync.shutdown()
        await container.campaign_orchestrator.shutdown()
        await dispose_engine()

    app = FastAPI(
        title="AutoResume API",
        version=cfg.app_version,
        description="Local-First AI Job Application & Progress Tracking Agent powered by DeepSeek & ego-browser",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "testserver"],
    )

    @app.middleware("http")
    async def protect_local_workbench(request: Request, call_next: Any) -> Any:
        origin = request.headers.get("origin")
        if origin and origin not in cfg.cors_origins and origin != str(request.base_url).rstrip("/"):
            return JSONResponse(status_code=403, content={"detail": "仅允许本地工作台访问。"})
        return await call_next(request)

    @app.exception_handler(StaleDataError)
    async def stale_revision(request: Request, exc: StaleDataError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "状态已更新，请刷新后重新核对。"})
    
    @app.exception_handler(BudgetExceededError)
    async def budget_exceeded_handler(
        request: Request, exc: BudgetExceededError
    ) -> JSONResponse:
        container: AppContainer | None = getattr(request.app.state, "container", None)
        if container is not None:
            await container.notifier.emit(
                event_type="budget.exceeded",
                title="DeepSeek 费用熔断告警",
                message=str(exc),
                level="error",
                payload={
                    "scope": exc.scope,
                    "current_rmb": exc.current_rmb,
                    "limit_rmb": exc.limit_rmb,
                    "task_id": exc.task_id,
                },
                requires_desktop_alert=True,
            )
        return JSONResponse(
            status_code=429,
            content={
                "detail": str(exc),
                "error_code": "BUDGET_EXCEEDED",
                "scope": exc.scope,
                "current_rmb": exc.current_rmb,
                "limit_rmb": exc.limit_rmb,
            },
        )

    @app.get("/api/health", tags=["health"])
    async def health_check(
        refresh_ego: bool = False,
        session: AsyncSession = Depends(get_session),
        container: AppContainer = Depends(get_container),
    ) -> dict[str, Any]:
        merged = await load_all_settings(session)
        daily_budget = float(merged.get("daily_budget_rmb", 10.0))
        budget_guard = BudgetGuard(daily_budget_rmb=daily_budget)
        today = await budget_guard.get_today_summary(session, daily_budget_rmb=daily_budget)

        ego_ok, ego_detail = await container.check_ego_available(refresh=refresh_ego)

        resumes_cnt = int((await session.execute(select(func.count(Resume.id)))).scalar_one() or 0)
        jobs_cnt = int((await session.execute(select(func.count(JobLead.id)))).scalar_one() or 0)
        apps_cnt = int((await session.execute(select(func.count(Application.id)))).scalar_one() or 0)
        chats_cnt = int((await session.execute(select(func.count(BossConversation.id)))).scalar_one() or 0)
        unread_boss = int(
            (
                await session.execute(
                    select(func.count(BossConversation.id)).where(
                        BossConversation.needs_attention.is_(True)
                    )
                )
            ).scalar_one()
            or 0
        )
        pending_hitl = int(
            (
                await session.execute(
                    select(func.count(AgentTask.id)).where(
                        AgentTask.status.in_(["awaiting_human", "awaiting_missing_field"])
                    )
                )
            ).scalar_one()
            or 0
        )

        return {
            "status": "ok",
            "version": cfg.app_version,
            "deepseek_configured": container.gateway.is_configured,
            "deepseek_model": container.gateway.primary_model,
            "ego_browser_available": ego_ok,
            "ego_detail": ego_detail,
            "ego_version": "v2.2.1",
            "is_off_peak": today["is_off_peak"],
            "pricing_period": today["pricing_label"],
            "today_cost_rmb": today["today_cost_rmb"],
            "daily_budget_rmb": today["daily_budget_rmb"],
            "cache_hit_rate": today["cache_hit_rate"],
            "budget": today,
            "pending_hitl_count": pending_hitl,
            "unread_boss_count": unread_boss,
            "channels": [c for c in container.channel_registry.list_channels() if c["channel_name"] == "boss"],
            "db_counts": {
                "resumes": resumes_cnt,
                "jobs": jobs_cnt,
                "applications": apps_cnt,
                "conversations": chats_cnt,
            },
        }

    # Mount REST API routers under /api
    app.include_router(chat.router, prefix="/api")
    app.include_router(campaigns.router, prefix="/api")
    app.include_router(browser_control.router, prefix="/api")
    app.include_router(resumes.router, prefix="/api")
    app.include_router(profile.router, prefix="/api")
    app.include_router(jobs.router, prefix="/api")
    app.include_router(applications.router, prefix="/api")
    app.include_router(boss.router, prefix="/api")
    app.include_router(analytics.router, prefix="/api")
    app.include_router(tasks.router, prefix="/api")
    app.include_router(settings_router.router, prefix="/api")
    if cfg.debug:
        app.include_router(dev.router, prefix="/api")

    # Mount WebSocket router at /ws/events
    app.include_router(ws.router)

    # Serve built React SPA from frontend/dist when present (never intercepts /api/* or /ws/*)
    dist_dir: Path = cfg.frontend_dist_dir
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> Any:
        if full_path.startswith(("api/", "ws/")) or full_path in ("api", "ws"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        index_html = dist_dir / "index.html"
        if not index_html.is_file():
            return JSONResponse(
                status_code=404,
                content={"detail": "Frontend dist not built yet. Run Vite on :5173 or `npm run build`."},
            )
        if full_path:
            candidate = (dist_dir / full_path).resolve()
            try:
                candidate.relative_to(dist_dir.resolve())
                if candidate.is_file():
                    return FileResponse(candidate)
            except ValueError:
                return JSONResponse(status_code=404, content={"detail": "Not Found"})
        return FileResponse(index_html)

    return app


app = create_app()
