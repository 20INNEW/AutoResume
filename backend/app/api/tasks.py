"""Stateful agent tasks, HITL resume/takeover, missing-field answers persistence, and cancellation."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import AppContainer, append_task_event, get_container
from app.db.models import AgentTask, CandidateProfile
from app.db.session import get_session
from app.llm.pii_scrubber import STANDARD_PII_PLACEHOLDERS

router = APIRouter(tags=["tasks"])


class ResumeTaskRequest(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
    note: str | None = None
    confirm_submit: bool = False
    resume_campaign: bool = False


def _serialize_task(task: AgentTask) -> dict[str, Any]:
    def _parse(raw: str | None, fallback: Any) -> Any:
        if not raw:
            return fallback
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return fallback

    missing_fields = _parse(task.missing_fields_json, [])
    metadata = _parse(task.metadata_json, {})
    if not isinstance(metadata, dict):
        metadata = {}

    events_list = [
        {
            "id": e.id,
            "task_id": e.task_id,
            "level": e.level,
            "event_type": e.event_type,
            "message": e.message,
            "payload": _parse(e.payload_json, None),
            "created_at": e.created_at.isoformat() if e.created_at else None,
        }
        for e in (task.events or [])
    ]

    return {
        "id": task.id,
        "task_type": task.task_type,
        "title": task.title,
        "status": task.status,
        "stage": task.stage,
        "company_name": metadata.get("company_name"),
        "job_title": metadata.get("job_title"),
        "application_id": task.related_entity_id,
        "ego_space_id": task.ego_space_id,
        "pause_reason": task.hitl_reason,
        "hitl_reason": task.hitl_reason,
        "hitl_type": task.hitl_type,
        "missing_fields": missing_fields if missing_fields else None,
        "preview_url": metadata.get("portal_url") or metadata.get("url"),
        "metadata": metadata,
        "error_message": task.error_message,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
        "events": events_list,
    }


@router.get("/tasks")
async def list_tasks(
    status: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    stmt = (
        select(AgentTask)
        .options(selectinload(AgentTask.events))
        .order_by(desc(AgentTask.updated_at), desc(AgentTask.created_at))
        .limit(100)
    )
    if status and status != "all":
        stmt = stmt.where(AgentTask.status == status)
    rows = (await session.execute(stmt)).scalars().all()
    items = [_serialize_task(r) for r in rows]
    return {"tasks": items, "items": items, "total": len(items)}


@router.post("/tasks/{task_id}/resume")
async def resume_task(
    task_id: str,
    payload: ResumeTaskRequest | None = None,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stmt = (
        select(AgentTask)
        .options(selectinload(AgentTask.events))
        .where(AgentTask.id == task_id)
    )
    task = (await session.execute(stmt)).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    if task.status in ("completed", "cancelled"):
        raise HTTPException(status_code=400, detail=f"任务当前已处于终态（{task.status}），无需恢复。")

    req = payload or ResumeTaskRequest()
    if req.confirm_submit or task.hitl_type == "pre_submit_confirm" or req.resume_campaign:
        raise HTTPException(403, "确认接管不能启动投递；请在 BOSS 方案核对后重新授权。")
    saved_profile_keys: list[str] = []

    # 1. If missing-field answers were provided, persist them permanently into candidate_profile
    if req.answers:
        try:
            missing_meta = json.loads(task.missing_fields_json or "[]")
        except json.JSONDecodeError:
            missing_meta = []
        meta_by_key = {}
        if isinstance(missing_meta, list):
            for item in missing_meta:
                if isinstance(item, dict):
                    k = item.get("key") or item.get("field_key")
                    if k:
                        meta_by_key[str(k)] = item

        for key, value in req.answers.items():
            clean_key = key.strip()
            clean_val = str(value).strip()
            if not clean_key or not clean_val:
                continue
            field_info = meta_by_key.get(clean_key, {})
            is_pii = bool(field_info.get("is_pii")) or (clean_key in STANDARD_PII_PLACEHOLDERS)
            placeholder = (
                STANDARD_PII_PLACEHOLDERS.get(clean_key, f"{{{{{clean_key.upper()}}}}}")
                if is_pii
                else None
            )
            existing = await session.get(CandidateProfile, clean_key)
            if existing is None:
                session.add(
                    CandidateProfile(
                        key=clean_key,
                        category=str(field_info.get("category") or "custom_qa"),
                        label=str(field_info.get("label") or clean_key),
                        value=clean_val,
                        is_pii=is_pii,
                        pii_placeholder=placeholder,
                    )
                )
            else:
                existing.value = clean_val
            saved_profile_keys.append(clean_key)

    # Acknowledgement never takes browser ownership or submits a form.
    took_over_browser = False
    task.status = "completed"
    task.stage = "resumed_and_completed"
    task.hitl_reason = None
    task.missing_fields_json = None
    await session.commit()

    detail_msg = "已完成人工接管，投递需回到 BOSS 方案再次确认。"
    if saved_profile_keys:
        detail_msg = f"已记忆 {len(saved_profile_keys)} 项新增字段到扩展档案（{', '.join(saved_profile_keys)}）。"
    if req.note:
        detail_msg = f"{detail_msg} 备注：{req.note}"

    await append_task_event(
        session,
        task_id=task.id,
        level="success",
        event_type="task_resumed",
        message=detail_msg,
        payload={"saved_profile_keys": saved_profile_keys, "took_over_browser": took_over_browser},
    )

    # Re-fetch with events
    refreshed = (
        await session.execute(
            select(AgentTask).options(selectinload(AgentTask.events)).where(AgentTask.id == task.id)
        )
    ).scalar_one()

    campaign_resumed = False
    await container.browser_control.clear_handoff_if_idle()

    await container.notifier.emit(
        event_type="task.resumed",
        title="任务已恢复完成",
        message=f"「{refreshed.title}」{detail_msg}",
        level="success",
        payload={"task_id": refreshed.id, "saved_profile_keys": saved_profile_keys},
    )
    return {
        "resumed": True,
        "saved_profile_keys": saved_profile_keys,
        "took_over_browser": took_over_browser,
        "campaign_resumed": campaign_resumed,
        "task": _serialize_task(refreshed),
    }


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    stmt = (
        select(AgentTask)
        .options(selectinload(AgentTask.events))
        .where(AgentTask.id == task_id)
    )
    task = (await session.execute(stmt)).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在。")

    task.status = "cancelled"
    task.stage = "cancelled"
    await session.commit()

    await append_task_event(
        session,
        task_id=task.id,
        level="warning",
        event_type="task_cancelled",
        message="用户已手动取消该自动化任务。",
    )

    refreshed = (
        await session.execute(
            select(AgentTask).options(selectinload(AgentTask.events)).where(AgentTask.id == task.id)
        )
    ).scalar_one()

    await container.browser_control.clear_handoff_if_idle()

    await container.notifier.emit(
        event_type="task.cancelled",
        title="任务已取消",
        message=f"已取消任务「{refreshed.title}」。",
        level="info",
        payload={"task_id": refreshed.id},
    )
    return {"cancelled": True, "task": _serialize_task(refreshed)}
