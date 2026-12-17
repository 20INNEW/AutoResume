"""Five-dimensional recruitment analytics and DeepSeek usage ledger endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.init_db import load_all_settings
from app.db.session import get_session
from app.services.analytics_service import get_analytics_overview, get_llm_usage_report

router = APIRouter(tags=["analytics"])


@router.get("/analytics/overview")
async def analytics_overview(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    settings_map = await load_all_settings(session)
    daily_budget = float(settings_map.get("daily_budget_rmb", 10.0))
    return await get_analytics_overview(session, daily_budget_rmb=daily_budget)


@router.get("/analytics/llm-usage")
async def analytics_llm_usage(
    limit: int = Query(default=100, ge=1, le=500),
    task_id: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    settings_map = await load_all_settings(session)
    daily_budget = float(settings_map.get("daily_budget_rmb", 10.0))
    return await get_llm_usage_report(session, limit=limit, daily_budget_rmb=daily_budget, task_id=task_id)
