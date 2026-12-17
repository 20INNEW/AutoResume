"""BOSS workbench. Only authorized background turns may write to the platform."""

from __future__ import annotations

import json
import time
from typing import Any, Literal
from pydantic import Field
from app.services import full_inbox as inbox, boss_policy
from app.db.models import InboxTask, InboxCursor, InboxMessage, LlmUsageLedger
from sqlalchemy import func

import asyncio
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.api.deps import AppContainer, get_container
from app.db.init_db import load_all_settings, save_settings
from app.db.models import Application, BossConversation, JobLead, Resume
from app.db.session import get_session
from app.services.boss_policy import authorized_campaign, current_grant, delivery_readiness, resume_only_granted
from app.services.boss_reply_service import (
    TERMINAL_GOAL_STATUSES,
    authorized_applications,
    bound_application,
    file_authorized,
    get_boss_autopilot_config,
    process_conversation_autopilot_turn,
    resume_delivery_state,
    serialize_boss_conversation,
)

router = APIRouter(tags=["boss"])


class BossScanRequest(BaseModel):
    process_pending: StrictBool = False
    run_autopilot: StrictBool = False


class BossSyncConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto_sync_enabled: StrictBool | None = None
    interval_minutes: int | None = None
    sync_scope: Literal["all","campaign"] | None = None
    backfill_days: Literal[7] | None = None
    fallback_seconds: int | None = Field(None,ge=10,le=60)
    deep_minutes: int | None = Field(None,ge=5,le=60)
    reply_mode: str | None = None
    auto_send_resume: StrictBool | None = None
    auto_exchange_wechat: StrictBool | None = None
    auto_schedule_interview: StrictBool | None = None
    max_auto_turns_per_chat: int | None = None
    reply_cooldown_seconds: int | None = None


class ConversationAutopilotPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    autopilot_enabled: StrictBool


@router.get("/boss/delivery-readiness")
async def get_boss_delivery_readiness(
    refresh: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await delivery_readiness(session, container, refresh=refresh)


@router.get("/boss/sync-status")
async def get_boss_sync_status(
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await container.boss_sync.get_status(session, container)


@router.patch("/boss/sync-config")
async def patch_boss_sync_config(
    payload: BossSyncConfigRequest,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    current = get_boss_autopilot_config(await load_all_settings(session))
    updates = {}
    for key in ("auto_sync_enabled", "auto_send_resume", "auto_exchange_wechat", "auto_schedule_interview"):
        value = getattr(payload, key)
        if value is None:
            continue
        if value and not current[key]:
            raise HTTPException(403, "不能在会话设置中扩大授权。请返回投递方案重新确认。")
        updates["boss_" + key] = value
    if payload.reply_mode is not None:
        if payload.reply_mode not in ("draft_only", current["reply_mode"]):
            raise HTTPException(403, "只能在此停止自动回复。开启需重新确认投递方案。")
        updates["boss_reply_mode"] = payload.reply_mode
    if payload.interval_minutes is not None:
        if not 1 <= payload.interval_minutes <= 240:
            raise HTTPException(400, "同步间隔必须为 1 至 240 分钟。")
        updates["boss_scan_interval_minutes"] = payload.interval_minutes
    if payload.max_auto_turns_per_chat is not None:
        if not 1 <= payload.max_auto_turns_per_chat <= current["max_auto_turns_per_chat"]:
            raise HTTPException(400, "单会话轮数只能调低，且至少为一轮。")
        updates["boss_max_auto_turns_per_chat"] = payload.max_auto_turns_per_chat
    if payload.reply_cooldown_seconds is not None:
        if not current["reply_cooldown_seconds"] <= payload.reply_cooldown_seconds <= 600:
            raise HTTPException(400, "回复冷却时间只能延长，最长为 600 秒。")
        updates["boss_reply_cooldown_seconds"] = payload.reply_cooldown_seconds
    if payload.sync_scope or payload.fallback_seconds or payload.deep_minutes:
        campaign = await boss_policy.current_grant(session)
        state = await inbox.cursor(session,campaign)
        if not state:
            raise HTTPException(403,"请先在会话页确认全量同步范围。")
        if payload.sync_scope=="campaign":
            state.approval=""
            updates.update(boss_reply_mode="draft_only",boss_auto_send_resume=False)
            await container.boss_sync.watch.stop(container)
        if payload.fallback_seconds:
            state.fallback_seconds=payload.fallback_seconds
        if payload.deep_minutes:
            state.deep_minutes=payload.deep_minutes
        if not updates:
            await session.commit()
    if updates:
        merged = await save_settings(session, updates)
        if updates.get("boss_auto_sync_enabled") is False:
            await container.boss_sync.watch.stop(container)
        container.scheduler.configure_jobs(merged)
    status = await container.boss_sync.get_status(session, container)
    await container.notifier.emit(
        event_type="boss.sync_status_updated", title="BOSS 会话设置已更新",
        message=status["reply_mode_label"], payload=status,
    )
    return status


async def _request_scopes(session: AsyncSession, cfg: dict[str, Any]) -> dict[tuple[str, str, str], str]:
    """Display-only scope. A live turn must independently recheck the binding before dispatch."""
    if not cfg["auto_send_resume"] or cfg["reply_mode"] != "draft_only":
        return {}
    campaign = await current_grant(session)
    if not campaign or not resume_only_granted(campaign):
        return {}
    resume = await session.get(Resume, campaign.resume_id)
    if not resume or not file_authorized(campaign, cfg, resume):
        return {}
    seen, duplicate = set(), set()
    matched = {}
    stmt = authorized_applications(campaign).add_columns(JobLead).options(
        load_only(Application.id, Application.account_key, Application.external_chat_id, Application.resume_id),
        load_only(JobLead.external_chat_id, JobLead.job_url, JobLead.delivery_stage, JobLead.evidence_json),
    )
    for app, lead in await session.execute(stmt):
        chat = app.external_chat_id
        if chat in seen:
            duplicate.add(chat)
        seen.add(chat)
        if (app.resume_id == resume.id and chat.strip() and not chat.startswith("boss_chat_")
                and resume_delivery_state(lead) == "not_sent"):
            matched[(app.account_key, app.id, chat)] = campaign.id
    return {key: value for key, value in matched.items() if key[2] not in duplicate}


@router.get("/boss/conversations")
async def list_boss_conversations(
    status: str | None = None,
    goal_status: str | None = None,
    auto_trigger: bool = Query(default=False),
    page: int = 1, page_size: int = 0, source: str = "", group: str = "",
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    # GET is pure, even for older clients which still send auto_trigger=true.
    stmt = select(BossConversation).order_by(
        desc(BossConversation.needs_attention), desc(BossConversation.updated_at)
    )
    campaign = await current_grant(session)
    state = await inbox.cursor(session,campaign)
    if campaign and campaign.account_key:
        stmt=stmt.where(BossConversation.account_key == campaign.account_key)
    if status and status != "all":
        stmt = stmt.where(BossConversation.status_enum == status)
    if goal_status and goal_status != "all":
        if goal_status == "active_following":
            stmt = stmt.where(
                BossConversation.autopilot_enabled.is_(True),
                BossConversation.status_enum != "rejected",
                BossConversation.wechat_exchanged.is_(False),
                BossConversation.interview_scheduled.is_(False),
                BossConversation.goal_status.in_(
                    ["active", "resume_requested", "screening_qa", "wechat_requested", "interview_scheduling"]
                ),
            )
        else:
            stmt = stmt.where(BossConversation.goal_status == goal_status)

    rows = (await session.execute(stmt)).scalars().all()
    config = get_boss_autopilot_config(await load_all_settings(session))
    scopes = await _request_scopes(session, config)
    items = [
        {**serialize_boss_conversation(r),
         "resume_request_campaign_id": scopes.get((r.account_key, r.application_id, r.external_chat_id))
         if not r.resume_sent and r.goal_status in ("active", "resume_requested", "screening_qa")
         and r.next_action not in ("human_review", "verify_delivery") and not r.handoff_reason else None}
        for r in rows
    ]
    if state:
        tasks={t.cid:t for t in (await session.scalars(select(InboxTask).where(InboxTask.account==state.account))).all()}
        costs=dict((await session.execute(select(LlmUsageLedger.task_id,func.sum(LlmUsageLedger.cost_rmb))
                       .where(LlmUsageLedger.task_id.in_(tasks.keys())).group_by(LlmUsageLedger.task_id))).all())
        for item in items:
            t=tasks.get(item["id"])
            item.update(source=t.source if t else "unknown",message_time=t.stamp if t else 0, unread=t.unread if t else 0,
                        inbox_stage=t.stage if t else "unindexed", last_checked=t.synced if t else 0,
                        history_complete=t.complete if t else False, inbox_detail=t.detail if t else "",
                        cost_rmb=costs.get(item["id"],0), salary=t.salary if t else "", city=t.city if t else "")
            if t:
                inbox.recover_times(item["thread_messages"],t)
            if t and item["goal_status"] not in inbox.EXCLUDED_GOALS:
                item["autopilot_enabled"]=bool(inbox.live(state) and config["auto_sync_enabled"]
                        and config["reply_mode"]!="draft_only" and t.job and item["next_action"]!="verify_delivery")
        if source:
            items=[i for i in items if i["source"]==source]
        if group:
            items=[i for i in items if {"pending":i["inbox_stage"]=="pending","unread":i["unread"]>0,
                "uncertain":i["next_action"]=="verify_delivery","managed":i["autopilot_enabled"],
                "human":i["goal_status"]=="needs_human","closed":i["goal_status"]=="closed_rejected"}.get(group)]
    total=len(items)
    if page_size:
        size=min(200,max(1,page_size))
        start=max(0,page-1)*size
        items=items[start:start+size]
    status = await container.boss_sync.get_status(session, container)
    return {
        "conversations": items, "items": items, "total": total,
        "needs_attention_count": sum(1 for r in rows if r.needs_attention),
        "milestones": status["milestones"],
        "autopilot_config": config,
        "sync_status": status,
        "auto_sync_triggered": False,
    }


@router.post("/boss/scan")
async def scan_boss_conversations(
    payload: BossScanRequest | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    if payload and (payload.run_autopilot or payload.process_pending):
        raise HTTPException(403, "手动巡检只读，不允许强制执行。")
    res = await container.boss_sync.run_sync(session, container, source="manual", run_autopilot=False)
    if res["status"] not in ("ok", "no_change"):
        raise HTTPException(403 if res["status"] == "blocked" else 409, res["message"])
    return res


@router.post("/boss/conversations/{conversation_id}/fetch-thread")
async def fetch_boss_conversation_thread(
    conversation_id: str,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    conv = await session.get(BossConversation, conversation_id)
    if conv is None:
        raise HTTPException(404, "BOSS 会话不存在。")
    state=await inbox.cursor(session,await current_grant(session))
    if state:
        task=await session.get(InboxTask,conv.id)
        if not task or task.account!=state.account or not (await load_all_settings(session)).get("boss_auto_sync_enabled"):
            raise HTTPException(409,"尚未索引该会话")
        task.stage="read"
        container.boss_sync.focus_until=0
        task.due=-1
        task.unread=0
        await session.commit()
        container.boss_sync.next_full=0
        return {"status":"ok","conversation":serialize_boss_conversation(conv),"queued":True}
    if container.boss_sync.is_syncing or container.browser_control.status != "idle":
        raise HTTPException(409,"浏览器忙，请稍后重试。")
    res = await process_conversation_autopilot_turn(
        session, conv=conv, container=container, execute_actions=False,
    )
    if res["status"] != "ok":
        raise HTTPException(403 if res["status"] == "blocked" else 409, res["block_reason"])
    return res


@router.patch("/boss/conversations/{conversation_id}/autopilot")
async def patch_boss_conversation_autopilot(
    conversation_id: str,
    payload: ConversationAutopilotPatch,
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    conv = await session.get(BossConversation, conversation_id)
    if conv is None:
        raise HTTPException(404, "BOSS 会话不存在。")
    task=await session.get(InboxTask,conv.id)
    if task:
        task.stage="idle" if payload.autopilot_enabled else "held"
        task.handled=task.latest
    if payload.autopilot_enabled:
        if conv.interview_scheduled or conv.wechat_exchanged or conv.goal_status in TERMINAL_GOAL_STATUSES:
            raise HTTPException(409, "会话已结束，请在 BOSS 本人跟进。")
        cfg = get_boss_autopilot_config(await load_all_settings(session))
        if not cfg["auto_sync_enabled"] or cfg["reply_mode"] == "draft_only":
            raise HTTPException(403, "已停止自动跟进，需先确认投递方案。")
        state=await inbox.cursor(session,await current_grant(session))
        active = await authorized_campaign(session, container, replies=not state, check_budget=True, task_id=conv.id)
        resolve=inbox.binding if state else bound_application
        if not active or not await resolve(session, active, conv):
            raise HTTPException(403, "没有当前账号、投递和简历的有效跟进授权，或预算不足。")
        if not conv.autopilot_enabled or conv.goal_status in ("needs_human", "paused_by_user"):
            conv.autopilot_enabled = True
            conv.goal_status = "active"
            conv.handoff_reason = ""
            conv.needs_attention = False
            # Do not replay the message which handed control to the user.
            conv.next_action = "await_hr"
    else:
        conv.autopilot_enabled = False
        if conv.goal_status not in TERMINAL_GOAL_STATUSES | {"needs_human"}:
            conv.goal_status = "paused_by_user"
            conv.next_action = "human_review"
    await session.commit()
    if not payload.autopilot_enabled:
        await container.boss_sync.watch.exclude(container, conv.external_chat_id)
    await session.refresh(conv)
    await container.notifier.emit(
        event_type="boss.conversation_updated", title="BOSS 会话跟进状态已更新",
        message="已恢复跟进新消息。" if conv.autopilot_enabled else "已停止此会话自动跟进。",
        payload={"conversation_id": conv.id, "autopilot_enabled": conv.autopilot_enabled},
    )
    return {"updated": True, "conversation": serialize_boss_conversation(conv)}


@router.post("/boss/conversations/{conversation_id}/auto-step")
@router.post("/boss/conversations/{conversation_id}/exchange-wechat")
@router.post("/boss/conversations/{conversation_id}/send-resume")
@router.post("/boss/conversations/{conversation_id}/send-reply")
async def reject_direct_write(conversation_id: str) -> None:
    raise HTTPException(403, "不允许强制单步或直接代发，请本人前往 BOSS 操作。")

class InboxApproval(BaseModel):
    model_config=ConfigDict(extra="forbid")
    mode: Literal["preview","auto"]
    confirmed: StrictBool
    confirmation_token: str
    backfill_days: Literal[7]
    attachment_name: str = ""
    routine_replies: StrictBool = False


@router.post("/boss/inbox/authorize")
async def authorize_inbox(body: InboxApproval, session: AsyncSession=Depends(get_session),
                          container: AppContainer=Depends(get_container)):
    manager=container.boss_sync
    for _ in range(80):
        if not manager.is_syncing:
            break
        await asyncio.sleep(0.25)
    if manager.is_syncing or container.browser_control.status!="idle":
        raise HTTPException(409,"浏览器忙，请在本轮操作结束后确认")
    campaign=await authorized_campaign(session,container)
    if not campaign or not body.confirmed or not inbox.approval(campaign):
        raise HTTPException(403,"请核实 BOSS 登录和当前方案")
    revision=boss_policy.campaign_state(campaign,json.loads(campaign.strategy_json))["confirmation_token"]
    if revision!=body.confirmation_token:
        raise HTTPException(409,"方案已改变，请重新确认")
    state=await session.get(InboxCursor,campaign.account_key)
    if body.mode=="auto":
        if not state or state.approval!=inbox.approval(campaign) or not state.last_ok or not state.reached_end:
            raise HTTPException(409,"请先完成全量收件箱只读索引")
        if not body.routine_replies:
            raise HTTPException(400,"请明确确认普通会话托管")
        resume=await session.get(Resume,campaign.resume_id)
        if not resume or body.attachment_name and body.attachment_name!=resume.file_name:
            raise HTTPException(409,"请核对附件简历")
    elif body.routine_replies or body.attachment_name:
        raise HTTPException(400,"只读同步不能开启外发")
    if not state:
        state=InboxCursor(account=campaign.account_key)
        session.add(state)
    if body.mode=="preview":
        state.started=time.time()
        state.reached_end=False
        state.epoch=(state.epoch or 0)+1
        state.offset_px=state.last_ok=state.deep=0
    state.mode=body.mode
    state.approval=inbox.approval(campaign)
    state.day=boss_policy.today() if body.mode=="auto" else ""
    state.attachment=body.attachment_name
    await manager.watch.stop(container)
    manager.head_at=manager.next_full=0
    config=await save_settings(session,{"boss_auto_sync_enabled":True,"boss_scan_interval_minutes":1,
        "boss_reply_mode":"full_auto" if body.routine_replies else "draft_only",
        "boss_auto_send_resume":bool(body.attachment_name),
        "boss_auto_exchange_wechat":False,"boss_auto_schedule_interview":False})
    container.scheduler.configure_jobs(config)
    return await manager.get_status(session,container)


@router.get("/boss/conversations/{conversation_id}/messages")
async def history(conversation_id:str,before:int|None=None,after:int|None=None,
                  size:int=Query(40,ge=1,le=150),session:AsyncSession=Depends(get_session)):
    task=await session.get(InboxTask,conversation_id)
    state=await inbox.cursor(session,await current_grant(session))
    if not task or not state or state.account!=task.account:
        raise HTTPException(404,"会话未索引")
    stmt=select(InboxMessage).where(InboxMessage.cid==conversation_id)
    if before is not None:
        stmt=stmt.where(InboxMessage.ordinal<before)
    if after is not None:
        stmt=stmt.where(InboxMessage.ordinal>after)
    rows=(await session.scalars(stmt.order_by(InboxMessage.ordinal if after is not None else
                                                InboxMessage.ordinal.desc()).limit(size+1))).all()
    data=[dict(json.loads(m.body),ordinal=m.ordinal) for m in rows[:size]]
    inbox.recover_times(data,task)
    return {"items":data if after is not None else data[::-1],"has_more":len(rows)>size,"complete":task.complete}
