"""Job leads pool, auto portal discovery, Boss job search, manual URL add, and batch approval."""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AppContainer,
    create_agent_task,
    get_container,
    get_profile_scrubber_and_dict,
    unavailable_in_boss_mode,
)
from app.db.init_db import load_all_settings
from app.db.models import JobLead, Resume
from app.db.session import get_session
from app.services.discovery_service import (
    add_manual_job_lead,
    discover_open_portals,
    extract_domain,
    serialize_job_lead,
)
from app.services.market_service import score_job_heuristic

logger = logging.getLogger(__name__)
router = APIRouter(tags=["jobs"])


class DiscoverPortalsRequest(BaseModel):
    target_roles: list[str] | None = None
    target_cities: list[str] | None = None
    industries: list[str] | None = None
    job_type: str | None = None


class SearchBossRequest(BaseModel):
    query: str = ""
    city: str = ""
    limit: int = 15
    resume_id: str | None = None


class ManualJobRequest(BaseModel):
    job_url: str
    company_name: str | None = None
    job_title: str | None = None
    industry: str | None = None
    city: str | None = None
    salary_range: str | None = None
    channel: str | None = None
    jd_text: str | None = None


class BatchApproveRequest(BaseModel):
    job_ids: list[str] = Field(default_factory=list)
    greetings: dict[str, str] = Field(default_factory=dict)
    action: str = "approve"  # approve | reject
    execute_browser: bool = False


@router.get("/jobs")
async def list_jobs(
    channel: str | None = None,
    approval_status: str | None = None,
    industry: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    stmt = select(JobLead).order_by(desc(JobLead.match_score), desc(JobLead.discovered_at))
    if channel and channel != "all":
        stmt = stmt.where(JobLead.channel == channel)
    if approval_status and approval_status != "all":
        stmt = stmt.where(JobLead.approval_status == approval_status)
    if industry and industry != "all":
        stmt = stmt.where(JobLead.industry == industry)

    rows = (await session.execute(stmt)).scalars().all()
    items = [serialize_job_lead(r) for r in rows]
    return {"jobs": items, "items": items, "total": len(items)}


@router.post("/jobs/discover-portals", dependencies=[Depends(unavailable_in_boss_mode)])
async def discover_portals_endpoint(
    payload: DiscoverPortalsRequest | None = None,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    req = payload or DiscoverPortalsRequest()
    settings_map = await load_all_settings(session)
    roles = req.target_roles or settings_map.get("target_roles") or ["后端开发工程师", "AI 应用工程师"]
    cities = req.target_cities or settings_map.get("target_cities") or ["北京", "上海", "杭州", "深圳"]
    industries = req.industries or settings_map.get("target_industries") or ["互联网", "人工智能", "游戏"]

    result = await discover_open_portals(
        session,
        target_roles=roles,
        target_cities=cities,
        target_industries=industries,
        gateway=container.gateway,
    )
    await container.notifier.emit(
        event_type="jobs.portals_discovered",
        title="全网网申入口发现完成",
        message=f"新发现 {result['discovered_count']} 个开放网申官网入口（跳过重复 {result['skipped_duplicates']} 条）。",
        level="success",
        payload={"discovered_count": result["discovered_count"]},
    )
    return result


@router.post("/jobs/search-boss", dependencies=[Depends(unavailable_in_boss_mode)])
async def search_boss_endpoint(
    payload: SearchBossRequest | None = None,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    req = payload or SearchBossRequest()
    settings_map = await load_all_settings(session)
    roles = settings_map.get("target_roles") or ["后端开发工程师"]
    cities = settings_map.get("target_cities") or ["北京"]
    query = req.query.strip() or str(roles[0])
    city = req.city.strip() or str(cities[0])

    # Load resume context for scoring
    resume: Resume | None = None
    if req.resume_id:
        resume = await session.get(Resume, req.resume_id)
    if resume is None:
        resume = (
            await session.execute(
                select(Resume).order_by(desc(Resume.is_default), desc(Resume.created_at)).limit(1)
            )
        ).scalar_one_or_none()
    skills: list[str] = []
    if resume is not None:
        try:
            structured = json.loads(resume.structured_json or "{}")
            if isinstance(structured.get("skills"), list):
                skills = [str(s) for s in structured["skills"]]
        except json.JSONDecodeError:
            pass

    scrubber, _ = await get_profile_scrubber_and_dict(session)
    ego_ok, ego_detail = await container.check_ego_available()
    if not ego_ok:
        return {
            "status": "unavailable",
            "discovered_count": 0,
            "items": [],
            "message": f"未检测到可用 ego-browser ({ego_detail})，请启动 Ego Lite 后重试 Boss 站内搜岗。",
        }

    search_res = await container.boss_adapter.search_jobs(
        query=query,
        city=city,
        limit=req.limit,
    )

    if search_res.status == "awaiting_human" and search_res.hitl is not None:
        task = await create_agent_task(
            session,
            task_type="boss_search",
            title=f"Boss直聘搜岗「{query}」· 等待人工登录/验证",
            status="awaiting_human",
            stage="hitl_gate",
            ego_space_id=search_res.space_id,
            hitl_reason=search_res.hitl.message,
            hitl_type=search_res.hitl.reason,
            metadata={"query": query, "city": city, "url": search_res.hitl.url},
            pii_scrubber=scrubber,
        )
        await container.notifier.emit(
            event_type="task.hitl_required",
            title="Boss直聘需要人工接管",
            message=search_res.hitl.message,
            level="warning",
            payload={"task_id": task.id, "space_id": search_res.space_id},
            requires_desktop_alert=True,
            pii_scrubber=scrubber,
        )
        return {
            "status": "awaiting_human",
            "task_id": task.id,
            "discovered_count": 0,
            "items": [],
            "message": search_res.hitl.message,
        }

    if search_res.status != "ok":
        return {
            "status": search_res.status,
            "discovered_count": 0,
            "items": [],
            "message": search_res.error or "Boss直聘搜岗未能返回结果，请检查 Ego Lite 登录状态。",
        }

    existing_urls = set((await session.execute(select(JobLead.job_url))).scalars().all())
    created: list[JobLead] = []
    for item in search_res.jobs:
        if not item.job_url or item.job_url in existing_urls:
            continue
        score, reasons, greeting = score_job_heuristic(
            resume_skills=skills,
            target_role=query,
            job_title=item.job_title,
            jd_text=item.jd_text,
            company_name=item.company_name,
        )
        lead = JobLead(
            channel="boss",
            company_name=item.company_name,
            company_domain=item.company_domain or extract_domain(item.job_url),
            industry=item.industry or "互联网",
            job_title=item.job_title,
            city=item.city or city,
            salary_range=item.salary_range or "薪资面议",
            job_url=item.job_url,
            jd_text=item.jd_text,
            match_score=item.match_score if item.match_score is not None else score,
            match_reasons_json=json.dumps(reasons, ensure_ascii=False),
            custom_greeting=item.custom_greeting or greeting,
            recommended_resume_id=resume.id if resume else None,
            approval_status="discovered",
        )
        session.add(lead)
        existing_urls.add(item.job_url)
        created.append(lead)

    if created:
        await session.commit()
        for lead in created:
            await session.refresh(lead)

    await container.notifier.emit(
        event_type="jobs.boss_searched",
        title="Boss直聘搜岗完成",
        message=f"搜索「{query}」({city}) 新增 {len(created)} 个候选岗位。",
        level="success",
        payload={"discovered_count": len(created)},
        pii_scrubber=scrubber,
    )
    return {
        "status": "ok",
        "discovered_count": len(created),
        "items": [serialize_job_lead(l) for l in created],
    }


@router.post("/jobs/manual", dependencies=[Depends(unavailable_in_boss_mode)])
async def add_manual_job(
    payload: ManualJobRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    if not payload.job_url.strip().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="请输入以 http:// 或 https:// 开头的有效岗位或官网链接。")

    lead = await add_manual_job_lead(
        session,
        job_url=payload.job_url,
        company_name=payload.company_name,
        job_title=payload.job_title,
        industry=payload.industry,
        city=payload.city,
        salary_range=payload.salary_range,
        channel=payload.channel,
        jd_text=payload.jd_text,
    )
    serialized = serialize_job_lead(lead)
    await container.notifier.emit(
        event_type="jobs.manual_added",
        title="已加入岗位候选池",
        message=f"已添加「{lead.company_name} · {lead.job_title}」({lead.channel})。",
        level="success",
        payload={"job_id": lead.id},
    )
    return serialized


@router.post("/jobs/batch-approve")
async def batch_approve_jobs(
    payload: BatchApproveRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    if not payload.job_ids:
        raise HTTPException(status_code=400, detail="请至少选择一个候选岗位。")
    if payload.action != "reject" or payload.execute_browser:
        raise HTTPException(403, "不能批量直投或将批准记录计作已投。请在 BOSS 策略中确认。")

    leads = (
        await session.execute(select(JobLead).where(JobLead.id.in_(payload.job_ids)))
    ).scalars().all()
    if not leads:
        raise HTTPException(status_code=404, detail="未找到对应的候选岗位。")

    if any(lead.approval_status != "discovered" or lead.campaign_id for lead in leads):
        raise HTTPException(409, "不能修改投递记录；请在工作台暂停或接管。")
    for lead in leads:
        lead.approval_status = "rejected"
        lead.delivery_stage = "skipped"
    await session.commit()
    return {"action": "reject", "updated_ids": [l.id for l in leads], "count": len(leads)}
