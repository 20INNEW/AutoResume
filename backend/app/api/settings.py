"""Application settings endpoints with live gateway, notifier, and scheduler hot-reload."""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AppContainer, get_container
from app.db.init_db import load_all_settings, save_settings
from app.db.session import get_session
from app.llm.budget_guard import MODEL_PRICING_TABLE
from app.services.boss_policy import current_grant

router = APIRouter(tags=["settings"])


def _mask_api_key(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    return "sk-****"


def _format_settings_response(
    raw: dict[str, Any],
    container: AppContainer,
) -> dict[str, Any]:
    api_key = str(raw.get("deepseek_api_key") or "")
    primary_model = str(raw.get("deepseek_model") or raw.get("deepseek_primary_model") or "deepseek-flash")
    portal_confirm = bool(
        raw.get("portal_submit_confirm", raw.get("require_portal_submit_confirm", True))
    )
    prefer_off_peak = bool(
        raw.get("prefer_off_peak_scan", raw.get("portal_scan_off_peak_only", True))
    )

    return {
        **raw,
        "deepseek_api_key": "",
        "deepseek_api_key_masked": _mask_api_key(api_key),
        "deepseek_api_key_set": bool(api_key.strip()),
        "deepseek_model": primary_model,
        "deepseek_primary_model": primary_model,
        "boss_auto_sync_enabled": raw.get("boss_auto_sync_enabled") is True,
        "boss_reply_mode": str(raw.get("boss_reply_mode") or "draft_only"),
        "boss_auto_exchange_wechat": False,
        "boss_auto_schedule_interview": False,
        "auto_portal_discovery_enabled": False,
        "boss_max_auto_turns_per_chat": max(1, min(20, int(raw.get("boss_max_auto_turns_per_chat", 8)))),
        "boss_reply_cooldown_seconds": max(0, min(600, int(raw.get("boss_reply_cooldown_seconds", 45)))),
        "boss_auto_propose_wechat_after_turns": max(
            1, min(10, int(raw.get("boss_auto_propose_wechat_after_turns", 2)))
        ),
        "boss_reply_goal": str(raw.get("boss_reply_goal") or "wechat_or_interview"),
        "portal_submit_confirm": portal_confirm,
        "require_portal_submit_confirm": portal_confirm,
        "prefer_off_peak_scan": prefer_off_peak,
        "portal_scan_off_peak_only": prefer_off_peak,
        "feishu_webhook_url": "",
        "wechat_notify_enabled": bool(raw.get("wechat_notify_enabled", False)),
        "email_notify_enabled": bool(raw.get("email_notify_enabled", False)),
        "notifiers": container.notifier.list_notifiers(),
        "scheduler_jobs": container.scheduler.get_jobs_status(),
    }


@router.get("/settings")
async def get_app_settings(
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    raw = await load_all_settings(session)
    return _format_settings_response(raw, container)


@router.put("/settings")
async def update_app_settings(
    payload: dict[str, Any] = Body(...),
    session: AsyncSession = Depends(get_session),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    current = await load_all_settings(session)
    updates: dict[str, Any] = {}

    for key, val in payload.items():
        if key in ("deepseek_api_key_masked", "deepseek_api_key_set", "notifiers", "scheduler_jobs", "feishu_webhook_url"):
            continue
        if key == "deepseek_api_key":
            # Only overwrite saved key when user explicitly provides a non-empty, unmasked key
            text = str(val or "").strip()
            if text and "****" not in text:
                updates["deepseek_api_key"] = text
            continue
        updates[key] = val

    for key in ("daily_budget_rmb", "per_task_budget_rmb"):
        if key in updates:
            value = updates[key]
            if type(value) not in (int, float) or value < 0 or value > 1e12 or not math.isfinite(value):
                raise HTTPException(422, "预算必须是非负有限金额，设为 0 将停止所有模型调用。")
    for key in ("deepseek_primary_model", "deepseek_fallback_model", "deepseek_model"):
        if key in updates and str(updates[key]).lower() not in MODEL_PRICING_TABLE:
            raise HTTPException(422, "仅可选择有明确费率的 DeepSeek 模型。")
    for key in ("boss_auto_send_resume", "boss_auto_sync_enabled"):
        if key in updates and updates[key] is not False and not (updates[key] is True and current.get(key) is True):
            raise HTTPException(403, "不能在设置中扩大授权，请重新核对投递方案。")
    for key in ("boss_auto_schedule_interview", "boss_auto_exchange_wechat", "auto_portal_discovery_enabled"):
        if key in updates and updates[key] is not False:
            raise HTTPException(403, "本期不允许自动换微信、约面或开启其他平台。")
    if "boss_reply_mode" in updates and updates["boss_reply_mode"] not in ("draft_only", current.get("boss_reply_mode")):
        raise HTTPException(403, "请在 BOSS 策略确认时授权回复。")
    active = await current_grant(session)
    for key, low, high in (
        ("boss_daily_apply_limit", 1, 150), ("boss_scan_interval_minutes", 1, 240),
        ("boss_max_auto_turns_per_chat", 1, int(current["boss_max_auto_turns_per_chat"]) if active else 20),
        ("boss_reply_cooldown_seconds", int(current["boss_reply_cooldown_seconds"]) if active else 0, 600),
    ):
        if key in updates and (type(updates[key]) is not int or not low <= updates[key] <= high):
            raise HTTPException(422, f"{key} 应在 {low} 至 {high} 范围内。")

    # Validate Boss long-horizon enum / numeric bounds
    if "boss_reply_mode" in updates:
        mode = str(updates["boss_reply_mode"] or "draft_only").strip().lower()
        updates["boss_reply_mode"] = mode if mode in ("draft_only", "semi_auto", "full_auto") else "draft_only"
    if "boss_reply_goal" in updates:
        rg = str(updates["boss_reply_goal"] or "wechat_or_interview").strip().lower()
        updates["boss_reply_goal"] = rg if rg in ("wechat_or_interview", "wechat_first", "interview_first") else "wechat_or_interview"
    if "boss_max_auto_turns_per_chat" in updates:
        try:
            updates["boss_max_auto_turns_per_chat"] = max(1, min(20, int(updates["boss_max_auto_turns_per_chat"])))
        except (TypeError, ValueError):
            updates.pop("boss_max_auto_turns_per_chat", None)
    if "boss_reply_cooldown_seconds" in updates:
        try:
            updates["boss_reply_cooldown_seconds"] = max(0, min(600, int(updates["boss_reply_cooldown_seconds"])))
        except (TypeError, ValueError):
            updates.pop("boss_reply_cooldown_seconds", None)

    # Keep canonical & frontend alias keys synchronized
    if "deepseek_model" in updates:
        updates["deepseek_primary_model"] = updates["deepseek_model"]
    elif "deepseek_primary_model" in updates:
        updates["deepseek_model"] = updates["deepseek_primary_model"]

    if "portal_submit_confirm" in updates:
        updates["require_portal_submit_confirm"] = bool(updates["portal_submit_confirm"])
    elif "require_portal_submit_confirm" in updates:
        updates["portal_submit_confirm"] = bool(updates["require_portal_submit_confirm"])

    if "prefer_off_peak_scan" in updates:
        updates["portal_scan_off_peak_only"] = bool(updates["prefer_off_peak_scan"])
    elif "portal_scan_off_peak_only" in updates:
        updates["prefer_off_peak_scan"] = bool(updates["portal_scan_off_peak_only"])

    merged = await save_settings(session, updates)
    if updates.get("boss_auto_sync_enabled") is False:
        await container.boss_sync.watch.stop(container)

    # Hot-update runtime singletons
    container.gateway.update_credentials(
        api_key=str(merged.get("deepseek_api_key") or current.get("deepseek_api_key") or ""),
        primary_model=str(merged.get("deepseek_primary_model") or "deepseek-flash"),
        fallback_model=str(merged.get("deepseek_fallback_model") or "deepseek-v4-pro"),
        daily_budget_rmb=float(merged.get("daily_budget_rmb", 10.0)),
        per_task_budget_rmb=float(merged.get("per_task_budget_rmb", 2.0)),
    )
    container.notifier.set_enabled(
        "windows_toast", bool(merged.get("windows_toast_enabled", True))
    )
    if container.scheduler.get_jobs_status():
        container.scheduler.configure_jobs(merged)

    await container.notifier.emit(
        event_type="settings.updated",
        title="系统设置已生效",
        message="DeepSeek 模型参数、人民币预算熔断与定时巡检策略已更新。",
        level="success",
    )
    if any(k.startswith("boss_") for k in updates) and hasattr(container, "boss_sync"):
        status_snap = await container.boss_sync.get_status(session, container)
        await container.notifier.emit(
            event_type="boss.sync_status_updated",
            title="Boss 长程跟进配置已同步",
            message=str(status_snap.get("reply_mode_label") or "Boss 巡检配置已更新"),
            level="info",
            payload=status_snap,
        )
    return _format_settings_response(merged, container)
