"""Resume management and market diagnosis API endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppContainer, get_container
from app.channels.boss_opening import document_path
from app.config import get_settings
from app.db.models import MarketInsight, Resume
from app.services.boss_policy import ensure_editable
from app.db.session import get_session
from app.services.chat_service import (
    handle_resume_uploaded_onboarding,
    sync_matched_roles_and_campaign,
)
from app.services.market_service import analyze_resume_market, serialize_market_insight
from app.services.resume_service import parse_and_store_resume, serialize_resume

router = APIRouter(tags=["resumes"])


class AnalyzeMarketRequest(BaseModel):
    target_role: str | None = None
    city: str | None = None


class PatchMatchedRolesRequest(BaseModel):
    role_id: str | None = None
    selected: bool | None = None
    selected_ids: list[str] | None = None
    roles: list[dict[str, Any]] | None = None


@router.get("/resumes")
async def list_resumes(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(Resume).order_by(desc(Resume.is_default), desc(Resume.created_at))
        )
    ).scalars().all()
    items = [serialize_resume(r) for r in rows]
    return {"resumes": items, "items": items, "total": len(items)}


@router.post("/resumes/upload")
async def upload_resume(
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    target_role: str = Form(default=""),
    set_as_default: bool = Form(default=False),
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    filename = file.filename or "resume.pdf"
    suffix = Path(filename).suffix.lower()
    if suffix not in (".pdf", ".docx", ".doc", ".txt", ".md"):
        raise HTTPException(
            status_code=400,
            detail="仅支持 PDF、DOCX、TXT 或 Markdown 格式的简历文件。",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传的简历文件为空。")

    await ensure_editable(session)
    resume = await parse_and_store_resume(
        session,
        filename=filename,
        content_bytes=content,
        title=title,
        target_role=target_role,
        set_as_default=set_as_default,
        gateway=container.gateway,
    )
    onboarding = await handle_resume_uploaded_onboarding(
        session,
        resume=resume,
        gateway=container.gateway,
        notifier=container.notifier,
    )
    serialized = serialize_resume(resume)
    pending = onboarding["insight"]["trend_summary"].get("pending_reason")
    await container.notifier.emit(
        event_type="resume.uploaded",
        title="简历已保存，待 AI 分析" if pending else "简历分析完成",
        message=pending or "BOSS 岗位建议已生成，请核对意向和授权范围。",
        level="warning" if pending else "success",
        payload={"resume_id": resume.id, "campaign_id": onboarding["campaign"]["id"]},
    )
    return {
        **serialized,
        **onboarding,
    }


@router.delete("/resumes/{resume_id}")
async def delete_resume(
    resume_id: str,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    await ensure_editable(session)
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="简历不存在。")

    was_default = resume.is_default
    file_path = resume.file_path
    await session.delete(resume)
    await session.flush()
    await ensure_editable(session)
    if was_default:
        next_resume = (
            await session.execute(select(Resume).order_by(desc(Resume.created_at)).limit(1))
        ).scalar_one_or_none()
        if next_resume is not None:
            next_resume.is_default = True
    await session.commit()

    try:
        document_path(resume_id).unlink(missing_ok=True)
    except (ValueError, OSError):
        pass
    # Clean up uploaded local file if it lives under uploads_dir
    if file_path:
        try:
            p = Path(file_path).resolve()
            if p.parent == get_settings().uploads_dir.resolve() and p.stem == resume_id and p.is_file():
                p.unlink(missing_ok=True)
        except OSError:
            pass

    await container.notifier.emit(
        event_type="resume.deleted",
        title="简历已删除",
        message=f"已移除简历记录（ID: {resume_id[:8]}）。",
        level="info",
    )
    return {"deleted": True, "id": resume_id}


@router.patch("/resumes/{resume_id}/default")
async def set_default_resume(
    resume_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_editable(session)
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="简历不存在。")

    await session.execute(update(Resume).values(is_default=False))
    await ensure_editable(session)
    resume.is_default = True
    await session.commit()
    await session.refresh(resume)
    return serialize_resume(resume)


@router.post("/resumes/{resume_id}/analyze-market")
async def analyze_market(
    resume_id: str,
    payload: AnalyzeMarketRequest | None = None,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    await ensure_editable(session)
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="简历不存在。")

    req = payload or AnalyzeMarketRequest()
    insight = await analyze_resume_market(
        session,
        resume=resume,
        target_role=req.target_role,
        city=req.city,
        gateway=container.gateway,
    )
    serialized = serialize_market_insight(insight)
    trend = serialized["trend_summary"]
    if trend.get("analysis_mode") == "pending_ai":
        code = {"budget": 429, "not_configured": 409, "missing_text": 422}.get(trend["pending_code"], 502)
        raise HTTPException(code, detail=f"简历已保留，待 AI 分析：{trend['pending_reason']}")
    await container.notifier.emit(
        event_type="market.analyzed",
        title="简历分析已更新",
        message="BOSS 岗位建议已更新，请核对后再加入草案。",
        level="success",
        payload={"insight_id": insight.id, "resume_id": resume.id},
    )
    return serialized


@router.get("/market-insights")
async def list_market_insights(
    resume_id: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    stmt = select(MarketInsight).order_by(desc(MarketInsight.created_at))
    if resume_id:
        stmt = stmt.where(MarketInsight.resume_id == resume_id)
    rows = (await session.execute(stmt)).scalars().all()
    items = [serialize_market_insight(r) for r in rows]
    return {"insights": items, "market_insights": items, "items": items, "total": len(items)}


@router.patch("/market-insights/{insight_id}/matched-roles")
async def patch_insight_matched_roles(
    insight_id: str,
    payload: PatchMatchedRolesRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    await ensure_editable(session)
    insight = await session.get(MarketInsight, insight_id)
    if insight is None:
        raise HTTPException(status_code=404, detail="市场诊断记录不存在。")
    return await sync_matched_roles_and_campaign(
        session,
        insight=insight,
        role_id=payload.role_id,
        selected=payload.selected,
        selected_ids=payload.selected_ids,
        roles_override=payload.roles,
        notifier=container.notifier,
    )


@router.patch("/resumes/{resume_id}/matched-roles")
async def patch_resume_matched_roles(
    resume_id: str,
    payload: PatchMatchedRolesRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    await ensure_editable(session)
    insight = (
        await session.execute(
            select(MarketInsight)
            .where(MarketInsight.resume_id == resume_id)
            .order_by(desc(MarketInsight.created_at))
            .limit(1)
        )
    ).scalar_one_or_none()
    if insight is None:
        raise HTTPException(status_code=404, detail="该简历尚未生成市场诊断记录。")
    return await sync_matched_roles_and_campaign(
        session,
        insight=insight,
        role_id=payload.role_id,
        selected=payload.selected,
        selected_ids=payload.selected_ids,
        roles_override=payload.roles,
        notifier=container.notifier,
    )
