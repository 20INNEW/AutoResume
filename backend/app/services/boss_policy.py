"""Single source of consent, account identity and daily BOSS quota.

Only the confirmation endpoint can grant access. Workers must re-read this state,
not infer permission from a task, message, UI setting or a previous browser run.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
import json
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.init_db import save_settings
from app.db.models import Application, ApplyCampaign, BossQuotaDay, JobLead
from app.llm.budget_guard import BudgetExceededError, SHANGHAI_TZ

MAX_DAILY = 150
GRANTED = ("active", "paused")


def today() -> str:
    return datetime.now(SHANGHAI_TZ).date().isoformat()


def campaign_state(campaign: ApplyCampaign, strategy: dict[str, Any]) -> dict[str, Any]:
    missing = []
    if not campaign.resume_id or campaign.resume_id.startswith("demo-"):
        missing.append("简历")
    for field, label in [
        ("target_roles", "意向岗位"), ("target_cities", "意向城市"),
        ("recruitment_types", "招聘类型（实习/校招等）"),
    ]:
        if not strategy.get(field):
            missing.append(label)
    if strategy.get("preferences_reviewed") is not True:
        missing.append("核对日薪、HR 活跃、数量及托管权限")
    return {
        "confirmation_token": f"{campaign.id}:{campaign.revision}",
        "missing_fields": missing,
        "authorized": campaign.authorization_status in GRANTED,
        "authorization_status": campaign.authorization_status or "none",
        "dry_run": bool(campaign.dry_run),
    }


async def current_grant(session: AsyncSession) -> ApplyCampaign | None:
    return await session.scalar(
        select(ApplyCampaign).where(ApplyCampaign.authorization_status.in_(GRANTED))
        .execution_options(populate_existing=True)
    )


async def ensure_editable(session: AsyncSession) -> None:
    if await session.scalar(select(ApplyCampaign.id).where(
        (ApplyCampaign.authorization_status.in_(GRANTED)) | (ApplyCampaign.status == "running")
    ).limit(1)):
        raise HTTPException(409, "请先停止当前托管或试跑，再修改策略和简历。")


def grant_matches(campaign: ApplyCampaign) -> bool:
    if not campaign.resume_id or not campaign.account_key or not campaign.grant_json or campaign.dry_run:
        return False
    try:
        grant = json.loads(campaign.grant_json)
        strategy = json.loads(campaign.strategy_json)
        if not isinstance(strategy, dict) or not isinstance(grant, dict):
            return False
        request_only = strategy.get("auto_send_resume") is True and strategy.get("auto_reply") is False
        return (grant["resume_id"] == campaign.resume_id
                and grant["account_key"] == campaign.account_key
                and grant["strategy"] == strategy
                and (not strategy.get("send_resume_on_match") or bool(grant.get("attachment_name")))
                and (not request_only or (grant.get("resume_request_only") is True
                                          and isinstance(grant.get("attachment_name"), str)
                                          and bool(grant["attachment_name"].strip())))
                and strategy["channels"] == ["boss"]
                and not campaign_state(campaign, strategy)["missing_fields"])
    except (KeyError, TypeError, ValueError):
        return False


def resume_only_granted(campaign: ApplyCampaign | None) -> bool:
    """Explicit permission for requested files only. Never confers ordinary reply rights."""
    if (not campaign or campaign.authorization_status not in GRANTED
            or campaign.authorized_day != today() or not grant_matches(campaign)):
        return False
    grant = json.loads(campaign.grant_json)
    return (grant.get("resume_request_only") is True
            and grant["strategy"].get("auto_send_resume") is True
            and grant["strategy"].get("auto_reply") is False)


async def account_identity(container: Any) -> str:
    """Never infer identity from a space ID, a display name or historical rows."""
    try:
        identity = await container.boss_adapter.get_account_identity()
    except Exception:
        return ""
    return identity.strip() if isinstance(identity, str) and len(identity) <= 128 else ""


async def authorized_campaign(
    session: AsyncSession, container: Any, *, replies: bool = False,
    check_budget: bool = False, task_id: str | None = None,
) -> ApplyCampaign | None:
    """Authorize existing inbox work. Pausing new contacts does not revoke inbox access."""
    campaign = await current_grant(session)
    if campaign is None or not grant_matches(campaign):
        return None
    key = campaign.account_key
    strategy = json.loads(campaign.strategy_json)
    if (check_budget and json.loads(campaign.grant_json).get("intern_answers") is True
            and campaign.authorized_day != today() and not strategy.get("repeat_daily")):
        return None
    if replies and not strategy.get("auto_reply"):
        return None
    ctrl = getattr(container, "browser_control", None)
    if ctrl and ctrl.status in ("handed_off", "paused"):
        return None
    if await account_identity(container) != key:
        return None
    if check_budget:
        from app.services.boss_receipts import streak
        if await streak(session, key) >= 20:
            return None
        if not container.gateway.is_configured:
            return None
        try:
            await container.gateway.budget_guard.check_budget(session, task_id=task_id)
        except BudgetExceededError:
            return None
    # An account check may take seconds. A concurrent stop wins.
    previous = campaign.grant_json
    await session.refresh(campaign)
    if (campaign.authorization_status not in GRANTED or campaign.grant_json != previous
            or not grant_matches(campaign) or (ctrl and ctrl.status in ("paused", "handed_off", "stopping"))):
        return None
    return campaign


async def quota(session: AsyncSession, key: str, limit: int = MAX_DAILY) -> dict[str, Any]:
    day = today()
    midnight = datetime.combine(datetime.fromisoformat(day).date(), time.min, SHANGHAI_TZ).astimezone(timezone.utc)
    sent = reserved = 0
    limited = False
    if key:
        sent = await session.scalar(select(func.count(Application.id)).where(
            Application.account_key == key, Application.channel == "boss",
            Application.applied_at >= midnight, Application.applied_at < midnight + timedelta(days=1),
        )) or 0
        # A crash or missing receipt must never cause a duplicate or extra contact.
        reserved = await session.scalar(select(func.count(JobLead.id)).where(
            JobLead.account_key == key, JobLead.channel == "boss", JobLead.dry_run.is_(False),
            JobLead.attempt_day == day,
            or_(JobLead.delivery_stage.in_(("opened", "uncertain")), JobLead.approval_status == "applying"),
        )) or 0
        refusal = await session.get(BossQuotaDay, (key, day), populate_existing=True)
        limited = bool(refusal and refusal.limited)
    return {
        "today_boss_applied": sent, "platform_daily_cap": MAX_DAILY,
        "recommended_initial_limit": 30, "platform_limited": limited,
        "reserved_today": reserved,
        "remaining_today": 0 if limited else max(0, min(limit, MAX_DAILY) - sent - reserved),
    }


async def delivery_readiness(session: AsyncSession, container: Any, refresh: bool = False) -> dict[str, Any]:
    ok, detail = await container.check_ego_available(refresh=refresh)
    active = await current_grant(session)
    # Reading the workbench never launches an account probe. Refresh is explicit.
    if refresh:
        idle = container.browser_control.status == "idle" and not container.boss_sync.is_syncing
        key = await account_identity(container) if ok and idle else ""
        container.campaign_orchestrator.verified_key = key
    else:
        key = container.campaign_orchestrator.verified_key if ok else ""
    matches = bool(key and (not active or active.account_key == key))
    limit = int(json.loads(active.strategy_json).get("daily_limit", MAX_DAILY)) if active and grant_matches(active) else MAX_DAILY
    return {
        "ego_browser_available": ok, "ego_detail": detail, "ego_executable_path": "",
        "account_verified": matches,
        **await quota(session, key if matches else "", limit),
    }


async def stop_campaign(session: AsyncSession, container: Any, campaign_id: str) -> dict[str, Any]:
    from app.services import boss_selection
    from app.services.chat_service import serialize_campaign

    owner = container.campaign_orchestrator
    owner.cancel(campaign_id)
    campaign = await session.get(ApplyCampaign, campaign_id, populate_existing=True)
    if campaign is None:
        raise HTTPException(404, "未找到投递方案。")
    was_granted = campaign.authorization_status in GRANTED
    await boss_selection.release(session, campaign_id, "已撤销授权，单岗任务已取消。")
    # Unlike progress updates, revocation is unconditional. Incrementing the version
    # here invalidates any launch/progress commit already waiting on its old revision.
    await session.execute(update(ApplyCampaign).where(ApplyCampaign.id == campaign_id).values(
        authorization_status="stopped", grant_json="", next_retry_at=None, status="paused",
        revision=ApplyCampaign.revision + 1,
        summary_log="本轮授权已撤销。新增投递和自动跟进均已停止。",
    ))
    if was_granted:
        merged = await save_settings(session, {
            "boss_auto_sync_enabled": False, "boss_reply_mode": "draft_only",
            "boss_auto_send_resume": False, "boss_auto_exchange_wechat": False,
            "boss_auto_schedule_interview": False,
        })
        await container.boss_sync.watch.stop(container)
        if container.scheduler.get_jobs_status():
            container.scheduler.configure_jobs(merged)
    else:
        await session.commit()
    ctrl = container.browser_control
    if ctrl.status != "handed_off" and (ctrl.campaign_id == campaign_id or (was_granted and ctrl.has_active_work)):
        await ctrl.request_stop(message="已停止投递及自动跟进。")
    await session.refresh(campaign)
    data = serialize_campaign(campaign)
    await container.notifier.emit(event_type="campaign_progress", title="BOSS 托管已停止",
                                  message=campaign.summary_log, level="warning", payload=data)
    return {"stopped": True, "campaign": data}
