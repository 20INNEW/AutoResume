"""Real-time Ego Lite Agent control REST endpoints (/api/agent/browser/*)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppContainer, get_container, unavailable_in_boss_mode
from app.services.boss_policy import current_grant, stop_campaign
from app.db.models import ApplyCampaign
from app.db.session import get_session

logger = logging.getLogger(__name__)
router = APIRouter(tags=["agent-browser"])


class ResumeBrowserRequest(BaseModel):
    resume_campaign: bool = True


class RunCuaTaskRequest(BaseModel):
    goal: str
    start_url: str | None = None
    space_name: str | None = None
    max_steps: int = 16
    attach_chat_card: bool = True


@router.get("/agent/browser/state")
async def get_browser_control_state(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Return the current real-time Ego Lite Agent control snapshot."""
    return container.browser_control.snapshot()


@router.post("/agent/browser/pause")
async def pause_browser_control(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Pause active Ego Lite browser automation at the current step boundary."""
    state = await container.browser_control.request_pause(
        message="已暂停 Agent 操控，可继续、一键接管或停止。"
    )
    return {"paused": state["status"] == "paused", "state": state}


@router.post("/agent/browser/handoff")
async def handoff_browser_control(
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Immediately yield Ego Lite TaskSpace control to the human user via `task.handOff()`."""
    ctrl = container.browser_control
    if ctrl.status == "idle" and not ctrl.has_active_work:
        return {
            "handed_off": False,
            "handed_off_browser": False,
            "state": ctrl.snapshot(),
        }

    space_id = ctrl.space_id
    page_label = ctrl.page_label
    current_url = ctrl.current_url

    # 1. Enter `handed_off` FIRST so any unwinding `session()` / killed step preserves `campaign_id`,
    #    closes the pause gate immediately, and never flashes `idle` or advances to the next step!
    state = await ctrl.mark_handed_off(
        reason="manual_intervention",
        message="已移交控制权给你（Ego Lite 可自由操作），完成后点击「归还 Agent」继续。",
        space_id=space_id,
        page_label=page_label,
        url=current_url,
    )

    # 2. Halt any mid-flight script subprocess so the Agent stops moving the cursor immediately
    await ctrl.terminate_active_processes()

    # 2b. Mark any running autonomous CUA tasks as handed_off cleanly
    cu_agent = getattr(container, "cu_agent", None)
    if cu_agent is not None:
        try:
            await cu_agent.mark_running_handed_off(
                container=container,
                reason="用户从顶部实时控制条一键接管了 Ego Lite 浏览器。",
            )
        except Exception as exc:
            logger.debug("Mark running CUA tasks handed_off skipped: %s", exc)

    # 3. Pause any running mass-apply campaign cleanly so it does not keep advancing while user takes over
    running_cids = set(container.campaign_orchestrator.running_campaign_ids())
    if ctrl.campaign_id:
        running_cids.add(ctrl.campaign_id)
    for cid in running_cids:
        try:
            camp = await session.get(ApplyCampaign, cid)
            if camp is not None and camp.status == "running":
                await container.campaign_orchestrator.pause_campaign(
                    session,
                    campaign_id=cid,
                    container=container,
                    reason="用户从顶部实时控制条一键接管了 Ego Lite 浏览器。",
                )
        except Exception as exc:
            logger.debug("Pause campaign %s during handoff skipped: %s", cid, exc)

    # 4. Call real Ego Lite `task.handOff()` to drop Ego Lite's agent-control lock
    handed_off_browser = False
    if space_id is not None:
        ego_ok, _ = await container.check_ego_available()
        if ego_ok:
            try:
                await asyncio.wait_for(
                    container.space_manager.hand_off(
                        space_id=space_id,
                        reason="manual_intervention",
                        message="用户已接管 Ego Lite 浏览器，操作完成后可点击「归还 Agent」继续。",
                        page_label=page_label,
                        url=current_url,
                    ),
                    timeout=10.0,
                )
                handed_off_browser = True
            except Exception as exc:
                logger.warning("Ego Lite handOff failed for space %s: %s", space_id, exc)

    return {
        "handed_off": True,
        "handed_off_browser": handed_off_browser,
        "state": ctrl.snapshot(),
    }


@router.post("/agent/browser/resume")
async def resume_browser_control(
    payload: ResumeBrowserRequest | None = None,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Release the local pause without starting work or reclaiming a handed-off space."""
    ctrl = container.browser_control
    was_handed_off = ctrl.status == "handed_off"
    state = await ctrl.request_resume(
        has_pending_work=False,
        message="已归还控制权；暂停的投递需重新确认。" if was_handed_off else "Agent 已继续执行。",
    )
    return {
        "resumed": True,
        "took_over_browser": False,
        "campaign_resumed": False,
        "state": state,
    }


@router.post("/agent/browser/stop")
async def stop_browser_control(
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Immediately stop active Agent browser control, release Ego Lite lock, and return to idle."""
    container.campaign_orchestrator.invalidate_pending_launches()
    ctrl = container.browser_control
    space_id = ctrl.space_id
    page_label = ctrl.page_label
    current_url = ctrl.current_url

    # Stop any running autonomous CUA tasks cleanly
    cu_agent = getattr(container, "cu_agent", None)
    if cu_agent is not None:
        try:
            await cu_agent.stop_all_running(
                container=container,
                reason="用户从顶部实时控制条停止了自主浏览器操控。",
            )
        except Exception as exc:
            logger.debug("Stop CUA tasks skipped: %s", exc)

    # A global stop must also revoke post-quota replies and cross-day scheduling.
    grant = await current_grant(session)
    ids = set(container.campaign_orchestrator.running_campaign_ids())
    if grant:
        ids.add(grant.id)
    for cid in ids:
        await stop_campaign(session, container, cid)

    state = await ctrl.request_stop(message="用户已停止 Agent 操控。")

    # Best-effort handOff so Ego Lite also drops its active agent indicator without closing user tabs
    released_browser = False
    if space_id is not None:
        ego_ok, _ = await container.check_ego_available()
        if ego_ok:
            try:
                await asyncio.wait_for(
                    container.space_manager.hand_off(
                        space_id=space_id,
                        reason="manual_intervention",
                        message="Agent 已停止操作，浏览器保持当前页面。",
                        page_label=page_label,
                        url=current_url,
                    ),
                    timeout=6.0,
                )
                released_browser = True
            except Exception as exc:
                logger.debug("Best-effort handOff on stop skipped: %s", exc)

    return {
        "stopped": True,
        "released_browser": released_browser,
        "state": state,
    }


@router.post("/agent/browser/screenshot")
async def capture_browser_screenshot(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Capture a fresh screenshot of the active agent-owned Ego Lite page for the expanded Live Drawer."""
    ctrl = container.browser_control
    if not ctrl.is_active or ctrl.space_id is None:
        return {"captured": False, "state": ctrl.snapshot()}

    # Never hijack Ego Lite ownership while the human user is operating the handed-off browser!
    if ctrl.status == "handed_off":
        return {"captured": False, "reason": "handed_off", "state": ctrl.snapshot()}

    ego_ok, _ = await container.check_ego_available()
    if not ego_ok:
        return {"captured": False, "state": ctrl.snapshot()}

    res = await container.hybrid_executor.capture_live_screenshot(
        space_id=ctrl.space_id,
        page_label=ctrl.page_label,
        space_name=ctrl.space_name or "autoresume-live",
    )
    return {
        "captured": bool(res.success),
        "state": ctrl.snapshot(),
    }


@router.get("/agent/browser/screenshot/{filename}")
@router.get("/agent/browser/screenshots/{filename}", include_in_schema=False)
async def get_browser_screenshot(
    filename: str,
    container: AppContainer = Depends(get_container),
) -> FileResponse:
    """Serve a validated live PNG screenshot strictly from `.runtime/screenshots`."""
    resolved = container.browser_control.resolve_screenshot_file(filename)
    if resolved is None:
        raise HTTPException(status_code=404, detail="截图不存在或不可访问。")
    return FileResponse(
        resolved,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/agent/cua/run", dependencies=[Depends(unavailable_in_boss_mode)])
async def run_cua_task_endpoint(
    payload: RunCuaTaskRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Start an autonomous DeepSeek-V4.1-Flash Computer Use task in Ego Lite."""
    goal = (payload.goal or "").strip()
    if not goal:
        raise HTTPException(status_code=400, detail="请提供具体的浏览器操控目标（goal）。")

    return await container.cu_agent.start_task(
        session,
        goal=goal,
        container=container,
        start_url=payload.start_url,
        space_name=payload.space_name,
        max_steps=payload.max_steps,
        attach_chat_card=payload.attach_chat_card,
    )


@router.get("/agent/cua/tasks/{task_id}")
async def get_cua_task_endpoint(
    task_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Return live status, step trail, and screenshots for a Computer Use task."""
    task = container.cu_agent.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="未找到对应的自主操控任务。")
    return {"task": task}


@router.post("/agent/cua/tasks/{task_id}/stop")
async def stop_cua_task_endpoint(
    task_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Stop a running autonomous Computer Use task immediately."""
    task = await container.cu_agent.stop_task(task_id, container=container)
    if task is None:
        raise HTTPException(status_code=404, detail="未找到对应的自主操控任务。")
    return {"stopped": True, "task": task}
