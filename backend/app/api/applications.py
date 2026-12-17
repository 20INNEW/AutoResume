"""Applications tracking, progress scanning, hybrid sandbox widget regeneration, and submit confirmation."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AppContainer,
    append_task_event,
    create_agent_task,
    get_container,
    get_profile_scrubber_and_dict,
)
from app.db.models import AgentTask, Application
from app.db.session import get_session
from app.api.deps import unavailable_in_boss_mode
from app.services.progress_service import (
    build_standard_progress_data,
    generate_or_get_progress_template,
    load_templates_map,
    normalize_stage,
    serialize_application_with_template,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["applications"])


@router.get("/applications")
async def list_applications(
    company: str | None = None,
    industry: str | None = None,
    channel: str | None = None,
    stage: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    stmt = select(Application).order_by(desc(Application.updated_at), desc(Application.applied_at))
    if company:
        stmt = stmt.where(Application.company_name.ilike(f"%{company.strip()}%"))
    if industry and industry != "all":
        stmt = stmt.where(Application.industry == industry)
    if channel and channel != "all":
        stmt = stmt.where(Application.channel == channel)
    if stage and stage != "all":
        stmt = stmt.where(Application.stage_normalized == stage)

    rows = (await session.execute(stmt)).scalars().all()
    templates_map = await load_templates_map(session)
    items = [
        await serialize_application_with_template(session, row, templates_map=templates_map)
        for row in rows
    ]
    return {"applications": items, "items": items, "total": len(items)}


async def _scan_single_application(
    session: AsyncSession,
    app_row: Application,
    container: AppContainer,
) -> dict[str, Any]:
    """Scan a single application's portal progress page with L1 DOM hash skip (0 LLM tokens)."""
    now = datetime.now(timezone.utc)
    ego_ok, ego_detail = await container.check_ego_available()
    target_url = app_row.progress_url or app_row.portal_url

    if not ego_ok or not target_url or app_row.channel == "boss":
        app_row.last_scanned_at = now
        await session.commit()
        await session.refresh(app_row)
        return {
            "application_id": app_row.id,
            "status": "no_change",
            "changed": False,
            "llm_tokens_used": 0,
            "message": (
                "Boss 渠道投递由 Boss 会话增量巡检同步。"
                if app_row.channel == "boss"
                else f"当前未连接实时 Ego Lite 浏览器（{ego_detail}），保留现有 DOM Hash ({app_row.last_dom_hash or 'none'})，0 Token 跳过。"
            ),
            "application": await serialize_application_with_template(session, app_row),
        }

    snap = await container.portal_adapter.scan_progress(
        target_url=target_url,
        last_dom_hash=app_row.last_dom_hash,
        company_name=app_row.company_name,
    )

    if snap.status == "awaiting_human" and snap.hitl is not None:
        scrubber, _ = await get_profile_scrubber_and_dict(session)
        task = await create_agent_task(
            session,
            task_type="portal_scan",
            title=f"{app_row.company_name} 官网进度巡检 · 需人工登录/验证",
            status="awaiting_human",
            stage="hitl_gate",
            ego_space_id=snap.space_id,
            related_entity_id=app_row.id,
            hitl_reason=snap.hitl.message,
            hitl_type=snap.hitl.reason,
            metadata={"company_name": app_row.company_name, "url": snap.hitl.url},
            pii_scrubber=scrubber,
        )
        await container.notifier.emit(
            event_type="task.hitl_required",
            title=f"{app_row.company_name} 巡检需要登录",
            message=snap.hitl.message,
            level="warning",
            payload={"task_id": task.id, "application_id": app_row.id},
            requires_desktop_alert=True,
            pii_scrubber=scrubber,
        )
        return {
            "application_id": app_row.id,
            "status": "awaiting_human",
            "task_id": task.id,
            "changed": False,
            "message": snap.hitl.message,
        }

    app_row.last_scanned_at = now
    if snap.status == "no_change" or not snap.changed:
        await session.commit()
        return {
            "application_id": app_row.id,
            "status": "no_change",
            "changed": False,
            "llm_tokens_used": 0,
            "message": "页面关键区域 DOM Hash 未变化，0 Token 跳过。",
            "application": await serialize_application_with_template(session, app_row),
        }

    if snap.status == "ok":
        new_raw = snap.stage_raw_label or app_row.stage_raw_label
        new_norm = snap.stage_normalized or normalize_stage(new_raw)
        old_norm = app_row.stage_normalized
        app_row.stage_normalized = new_norm
        app_row.stage_raw_label = new_raw
        if snap.dom_hash:
            app_row.last_dom_hash = snap.dom_hash

        progress_data = build_standard_progress_data(
            stage_normalized=new_norm,
            stage_raw_label=new_raw,
            note=snap.raw_text[:220] if snap.raw_text else f"官网最新状态：{new_raw}",
        )
        progress_data["is_complex_layout"] = bool(snap.is_complex_layout)
        progress_data["layout_signals"] = snap.layout_signals
        if snap.structured_items:
            progress_data["structured_items"] = snap.structured_items
        app_row.progress_data_json = json.dumps(progress_data, ensure_ascii=False)
        await session.commit()

        await generate_or_get_progress_template(
            session,
            company_domain=app_row.company_domain,
            company_name=app_row.company_name,
            progress_data=progress_data,
            gateway=container.gateway,
            force_regenerate=False,
        )
        if new_norm != old_norm:
            await container.notifier.emit(
                event_type="application.progress_changed",
                title=f"{app_row.company_name} 投递进度变更",
                message=f"「{app_row.job_title}」进度更新为：{new_raw}",
                level="success" if new_norm in ("interview_1", "interview_2", "hr_interview", "offer") else "info",
                payload={"application_id": app_row.id, "stage": new_norm},
                requires_desktop_alert=new_norm in ("written_test", "interview_1", "interview_2", "hr_interview", "offer"),
            )

    await session.refresh(app_row)
    return {
        "application_id": app_row.id,
        "status": snap.status,
        "changed": snap.changed,
        "application": await serialize_application_with_template(session, app_row),
    }


@router.post("/applications/{application_id}/scan", dependencies=[Depends(unavailable_in_boss_mode)])
async def scan_application(
    application_id: str,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    app_row = await session.get(Application, application_id)
    if app_row is None:
        raise HTTPException(status_code=404, detail="投递记录不存在。")
    return await _scan_single_application(session, app_row, container)


@router.post("/applications/scan-all", dependencies=[Depends(unavailable_in_boss_mode)])
async def scan_all_applications(
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    rows = (await session.execute(select(Application))).scalars().all()
    results: list[dict[str, Any]] = []
    changed_count = 0
    portal_rows = [r for r in rows if r.channel != "boss" and (r.progress_url or r.portal_url)]
    ego_ok, _ = await container.check_ego_available()

    async def _run_scans() -> None:
        nonlocal changed_count
        ctrl = container.browser_control
        for row in rows:
            if ctrl.is_stopped:
                break
            try:
                await ctrl.wait_if_paused()
            except Exception:
                break
            res = await _scan_single_application(session, row, container)
            results.append(res)
            if res.get("changed"):
                changed_count += 1
            if res.get("status") == "awaiting_human":
                break

    if ego_ok and portal_rows:
        async with container.browser_control.session(
            action=f"正在巡检 {len(portal_rows)} 条官网投递进度",
            site="企业网申官网",
            tier="L1",
        ):
            await _run_scans()
    else:
        await _run_scans()

    await container.notifier.emit(
        event_type="applications.scan_all_done",
        title="全量进度巡检完成",
        message=f"已完成 {len(results)} 条投递记录检查，发现 {changed_count} 处进度更新（未变化项 0 Token 跳过）。",
        level="success",
        payload={"total_scanned": len(results), "changed_count": changed_count},
    )
    return {
        "total_scanned": len(results),
        "changed_count": changed_count,
        "results": results,
    }


@router.post("/applications/{application_id}/regenerate-widget")
async def regenerate_widget(
    application_id: str,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    app_row = await session.get(Application, application_id)
    if app_row is None:
        raise HTTPException(status_code=404, detail="投递记录不存在。")

    try:
        progress_data = json.loads(app_row.progress_data_json or "{}")
    except json.JSONDecodeError:
        progress_data = build_standard_progress_data(
            stage_normalized=app_row.stage_normalized,
            stage_raw_label=app_row.stage_raw_label,
        )
    progress_data["is_complex_layout"] = True

    tpl = await generate_or_get_progress_template(
        session,
        company_domain=app_row.company_domain,
        company_name=app_row.company_name,
        progress_data=progress_data,
        gateway=container.gateway,
        force_regenerate=True,
    )
    app_row.progress_data_json = json.dumps(progress_data, ensure_ascii=False)
    await session.commit()
    await session.refresh(app_row)

    await container.notifier.emit(
        event_type="application.widget_regenerated",
        title=f"{app_row.company_name} 专属进度条已更新",
        message=f"已为 {app_row.company_domain} 生成并缓存 v{tpl.version} 沙箱进度组件（安全校验通过）。",
        level="success",
        payload={"application_id": app_row.id, "company_domain": tpl.company_domain, "version": tpl.version},
    )
    return await serialize_application_with_template(session, app_row)


@router.post("/applications/{application_id}/submit-confirm", dependencies=[Depends(unavailable_in_boss_mode)])
async def confirm_application_submit(
    application_id: str,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    app_row = await session.get(Application, application_id)
    if app_row is None:
        raise HTTPException(status_code=404, detail="投递记录不存在。")

    # Also locate any awaiting_human submit-confirm task tied to this application/lead
    linked_task = (
        await session.execute(
            select(AgentTask)
            .where(
                AgentTask.status == "awaiting_human",
                AgentTask.related_entity_id.in_([x for x in (app_row.id, app_row.job_lead_id) if x]),
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    browser_submitted = False
    if linked_task and linked_task.ego_space_id and linked_task.ego_space_id.isdigit():
        ego_ok, _ = await container.check_ego_available()
        if ego_ok:
            res = await container.portal_adapter.confirm_submit(
                space_id=int(linked_task.ego_space_id)
            )
            browser_submitted = bool(res.success)

    app_row.needs_submit_confirm = False
    if app_row.stage_normalized == "applied":
        app_row.stage_raw_label = "已确认提交网申"
    await session.commit()

    if linked_task is not None:
        linked_task.status = "completed"
        linked_task.stage = "submitted"
        await session.commit()
        await append_task_event(
            session,
            task_id=linked_task.id,
            level="success",
            event_type="submit_confirmed",
            message=f"用户已放行「{app_row.company_name} · {app_row.job_title}」官网最终提交。",
        )

    await container.notifier.emit(
        event_type="application.submit_confirmed",
        title=f"{app_row.company_name} 网申已确认提交",
        message=f"「{app_row.job_title}」提交闸门已放行，已转入进度追踪状态。",
        level="success",
        payload={"application_id": app_row.id, "browser_submitted": browser_submitted},
    )
    await session.refresh(app_row)
    return {
        "confirmed": True,
        "browser_submitted": browser_submitted,
        "application": await serialize_application_with_template(session, app_row),
    }
