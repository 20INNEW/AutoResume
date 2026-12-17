"""Developer-only demo seed endpoint (strictly gated behind opt-in flag; never used on startup)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppContainer, get_container
from app.db.session import get_session
from app.services.demo_seed import seed_demo_data

router = APIRouter(tags=["dev"])


@router.post("/dev/seed-demo")
async def seed_demo_endpoint(
    confirm_dev_seed: bool = Query(
        default=False,
        description="Explicit opt-in flag required for developer demo seeding.",
    ),
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    if not confirm_dev_seed:
        raise HTTPException(
            status_code=400,
            detail="AutoResume 默认严格零假数据。仅限开发调试时显式传入 ?confirm_dev_seed=true 方可写入演示数据。",
        )
    result = await seed_demo_data(session)
    await container.notifier.emit(
        event_type="demo.seeded",
        title="开发演示数据已写入",
        message=result["message"],
        level="success",
        payload=result.get("counts", {}),
    )
    return result
