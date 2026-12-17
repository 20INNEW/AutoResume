"""Autonomous mass-apply campaign lifecycle endpoints (/api/campaigns/*)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppContainer, get_container
from app.db.init_db import load_all_settings
from app.db.models import ApplyCampaign, Resume
from app.db.session import get_session
from app.services.boss_policy import ensure_editable, stop_campaign
from app.services.campaign_service import get_campaign_queue, retry_apply_queue_lead
from app.services.chat_service import (
    get_active_campaign,
    normalize_strategy,
    serialize_campaign,
)

router = APIRouter(tags=["campaigns"])


class LaunchCampaignRequest(BaseModel):
    strategy: dict[str, Any] | None = None
    confirmed: StrictBool = False
    confirmation_token: str = ""
    dry_run: StrictBool = False
    routine_replies: StrictBool | None = None
    resume_on_request: StrictBool | None = None
    attachment_name: StrictStr | None = None


class SelectedJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    campaign_id: str
    updated_at: str


class PatchActiveStrategyRequest(BaseModel):
    add_role: str | None = None
    add_company: str | None = None
    remove_role: str | None = None
    remove_company: str | None = None
    strategy: dict[str, Any] | None = None


@router.get("/campaigns/active")
async def get_active_campaign_endpoint(
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    campaign = await get_active_campaign(session)
    return {
        "campaign": serialize_campaign(campaign) if campaign is not None else None,
    }


@router.patch("/campaigns/active/strategy")
async def patch_active_campaign_strategy(
    payload: PatchActiveStrategyRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Zero-LLM update to add/remove a recommended role/company or patch active campaign strategy."""
    await ensure_editable(session)
    patch = payload.strategy or {}
    if patch.get("channels", ["boss"]) != ["boss"]:
        raise HTTPException(409, "本期仅支持 BOSS 直聘，请重新保存仅 BOSS 的策略。")
    if "boss_greeting_mode" in patch and patch["boss_greeting_mode"] not in ("auto", "custom_only"):
        raise HTTPException(422, "本期请使用 AI 定制招呼。")
    for key in ("auto_reply", "auto_send_resume", "send_resume_on_match", "preferences_reviewed",
                "repeat_daily", "fill_quota", "allow_negotiable_salary"):
        if key in patch and type(patch[key]) is not bool:
            raise HTTPException(422, f"{key} 必须为布尔值。")
    if "daily_limit" in patch and (type(patch["daily_limit"]) is not int or not 1 <= patch["daily_limit"] <= 150):
        raise HTTPException(422, "每日目标应为 1–150 岗。")
    if patch.get("salary_min_daily") is not None and (type(patch["salary_min_daily"]) is not int or patch["salary_min_daily"] < 0):
        raise HTTPException(422, "日薪应为非负整数或不限。")
    if "hr_active_filter" in patch and patch["hr_active_filter"] not in ("all", "today", "online", "3days", "week", "month"):
        raise HTTPException(422, "请核对 HR 活跃度。")
    for key in ("target_roles", "target_cities", "recruitment_types"):
        if key in patch and (not isinstance(patch[key], list) or any(not isinstance(x, str) or not x.strip() for x in patch[key])):
            raise HTTPException(422, f"请核对 {key}。")
    if any(stage not in ("intern", "campus", "social", "autumn", "spring") for stage in patch.get("recruitment_types", [])):
        raise HTTPException(422, "请核对招聘类型。")
    campaign = await get_active_campaign(session)
    created_from_stop = bool(campaign and campaign.authorization_status == "stopped")
    if campaign is None or campaign.authorization_status == "stopped" or (not campaign.dry_run and campaign.status in ("completed", "failed")):
        settings_map = await load_all_settings(session)
        default_resume = (
            await session.execute(
                select(Resume).order_by(desc(Resume.is_default), desc(Resume.created_at)).limit(1)
            )
        ).scalar_one_or_none()
        seed_base: dict[str, Any] = {
            "target_cities": settings_map.get("target_cities") or [],
            "target_industries": settings_map.get("target_industries") or [],
            "daily_limit": int(settings_map.get("boss_daily_apply_limit", 30)),
        }
        if campaign is not None:
            try:
                prev_strat = json.loads(campaign.strategy_json or "{}")
                if isinstance(prev_strat, dict):
                    seed_base = {**seed_base, **prev_strat}
            except json.JSONDecodeError:
                pass
        elif default_resume and default_resume.target_role:
            seed_base["target_roles"] = [default_resume.target_role.strip()]

        campaign = ApplyCampaign(
            resume_id=campaign.resume_id if campaign and campaign.resume_id else (default_resume.id if default_resume else None),
            status="draft",
            strategy_json=json.dumps(normalize_strategy(seed_base), ensure_ascii=False),
            summary_log="已从推荐岗位初始化投递策略。",
        )
        session.add(campaign)
        await session.flush()

    try:
        current = normalize_strategy(json.loads(campaign.strategy_json or "{}"))
    except json.JSONDecodeError:
        current = normalize_strategy(None)

    merged = normalize_strategy(payload.strategy, base=current)
    if payload.add_role and payload.add_role.strip():
        role_val = payload.add_role.strip()
        if role_val not in merged["target_roles"]:
            merged["target_roles"] = [role_val, *merged["target_roles"]][:8]
    if payload.remove_role and payload.remove_role.strip():
        rem_role = payload.remove_role.strip()
        remaining = [r for r in merged["target_roles"] if r != rem_role]
        merged["target_roles"] = remaining
    if payload.add_company and payload.add_company.strip():
        comp_val = payload.add_company.strip()
        if comp_val not in merged["priority_companies"]:
            merged["priority_companies"] = [*merged["priority_companies"], comp_val][:12]
    if payload.remove_company and payload.remove_company.strip():
        rem_comp = payload.remove_company.strip()
        merged["priority_companies"] = [c for c in merged["priority_companies"] if c != rem_comp]

    merged["preferences_reviewed"] = patch.get("preferences_reviewed") is True
    if merged["preferences_reviewed"] or created_from_stop:
        merged["send_resume_on_match"] = patch.get("send_resume_on_match") is True
    merged["boss_greeting_mode"] = "custom_only"
    campaign.strategy_json = json.dumps(merged, ensure_ascii=False)
    campaign.dry_run = False
    campaign.status = "draft"
    await session.commit()
    await session.refresh(campaign)
    serialized = serialize_campaign(campaign)
    await container.notifier.emit(
        event_type="campaign_strategy_updated",
        title="投放策略已更新",
        message=f"已更新目标城市/岗位与筛选规则（上限 {merged['daily_limit']} 岗）。",
        level="info",
        payload={"campaign": serialized},
    )
    return {
        "updated": True,
        "campaign": serialized,
    }


@router.get("/campaigns/queue")
async def get_campaign_queue_endpoint(
    campaign_id: str | None = None,
    status: str | None = Query(default="all"),
    limit: int = Query(default=200, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await get_campaign_queue(
        session,
        campaign_id=campaign_id,
        status=status,
        limit=limit,
    )


@router.get("/campaigns/review")
async def review(campaign_id: str, view: str = "pending", page: int = Query(1, ge=1),
                 size: int = Query(25, ge=1, le=100), snapshot: str = "", focus: str = "",
                 session: AsyncSession = Depends(get_session)):
    from app.services.boss_selection import review_page
    if view not in ("pending", "records", "unresolved", "notices"):
        raise HTTPException(400, "无效的列表")
    return await review_page(session, campaign_id, view, page, size, snapshot, focus)


@router.post("/campaigns/review/{task_id}/ack")
async def acknowledge(task_id: str, version: int, read: bool = False,
                      session: AsyncSession = Depends(get_session)):
    from sqlalchemy import update
    from app.db.models import Handpick
    await session.execute(update(Handpick).where(
        Handpick.lead_id == task_id, Handpick.version == version,
    ).values(notice=version, **({"seen": version} if read else {})))
    await session.commit()
    return {"ok": True}


@router.post("/campaigns/queue/{job_lead_id}/request-agent")
async def request_job_agent(
    job_lead_id: str, payload: SelectedJobRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await container.campaign_orchestrator.request_agent(
        session, container=container, job_lead_id=job_lead_id,
        campaign_id=payload.campaign_id, updated_at=payload.updated_at,
    )


@router.post("/campaigns/queue/{job_lead_id}/retry-apply")
async def retry_campaign_queue_lead_endpoint(
    job_lead_id: str,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return await retry_apply_queue_lead(
            session,
            job_lead_id=job_lead_id,
            container=container,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="队列中的岗位记录不存在。") from exc


@router.post("/campaigns/{campaign_id}/launch")
async def launch_campaign_endpoint(
    campaign_id: str,
    payload: LaunchCampaignRequest | None = None,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    req = payload or LaunchCampaignRequest()
    try:
        campaign = await container.campaign_orchestrator.launch_campaign(
            session,
            campaign_id=campaign_id,
            container=container,
            strategy_override=req.strategy,
            confirmed=req.confirmed,
            confirmation_token=req.confirmation_token,
            dry_run=req.dry_run,
            routine_replies=req.routine_replies, resume_on_request=req.resume_on_request,
            attachment_name=req.attachment_name,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="海投策略不存在。") from exc

    return {
        "launched": True,
        "campaign": campaign,
        "canvas_focus": "progress",
    }


@router.post("/campaigns/{campaign_id}/pause")
async def pause_campaign_endpoint(
    campaign_id: str,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        campaign = await container.campaign_orchestrator.pause_campaign(
            session,
            campaign_id=campaign_id,
            container=container,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="海投策略不存在。") from exc

    return {
        "paused": True,
        "campaign": campaign,
    }


@router.post("/campaigns/{campaign_id}/stop")
async def revoke_campaign(
    campaign_id: str, session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await stop_campaign(session, container, campaign_id)
