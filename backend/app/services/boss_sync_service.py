"""Automatic background Boss直聘 conversation sync & long-horizon autopilot reply orchestrator."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.db.init_db import load_all_settings
from app.db.models import BossConversation, CandidateProfile, JobLead
from app.llm.pii_scrubber import PIIScrubber
from app.services.boss_inbox_watch import EXCLUDED_GOALS, BossInboxWatch, WatchTarget, still_authorized
from app.services.notifier import NotificationEvent
from app.services.boss_policy import authorized_campaign, current_grant, grant_matches, resume_only_granted
from app.db.session import get_session_factory
from app.services.boss_reply_service import (
    _clean,
    _enabled,
    authorized_applications,
    handoff_signal,
    require_human,
    get_boss_autopilot_config,
    get_boss_milestone_summary,
    pending_file_request,
    process_conversation_autopilot_turn,
    resume_delivery_state,
)

logger = logging.getLogger(__name__)


class BossSyncManager:
    """Coordinates scheduled, post-campaign, and manual read-only Boss chat syncs + long-horizon replies."""

    def __init__(self) -> None:
        self.last_synced_at: datetime | None = None
        self.is_syncing: bool = False
        self.last_sync_status: str = "idle"
        self.last_sync_message: str = ""
        self._lock = asyncio.Lock()
        self._bg_task: asyncio.Task[Any] | None = None
        self.watch = BossInboxWatch()
        self.drafts: dict[str, tuple[tuple, asyncio.Task]] = {}
        self._model_slot = asyncio.Semaphore(1)
        self._recovery = None
        self.next_full = 0
        self.head_at = 0
        self.focus_until = 0

    def start_recovery(self, container):
        """Only the idle owner may process due receipts between normal scans."""
        from app.db.models import ApplyCampaign, BossDispatch, utcnow

        async def poll():
            while True:
                await asyncio.sleep(3)
                if self.is_syncing or container.campaign_orchestrator.running_campaign_ids():
                    continue
                try:
                    async with get_session_factory()() as db:
                        from app.services.full_inbox import cursor
                        full = await cursor(db,await current_grant(db))
                        due = await db.scalar(select(BossDispatch.seq).outerjoin(JobLead).outerjoin(
                            ApplyCampaign, ApplyCampaign.id == JobLead.campaign_id).where(
                            BossDispatch.due <= utcnow(), ApplyCampaign.authorization_status.in_(("active", "paused")) |
                            ((BossDispatch.lead_id.is_(None)) & (BossDispatch.account == (full.account if full else "")))
                        ).limit(1))
                        if (due and container.browser_control.status == "idle" and
                                not container.campaign_orchestrator.running_campaign_ids()):
                            await self.run_sync(db, container, source="receipts", run_autopilot=False)
                        elif (full and time.monotonic()>=self.next_full and container.browser_control.status=="idle"
                              and not container.campaign_orchestrator.running_campaign_ids()
                              and (await load_all_settings(db)).get("boss_auto_sync_enabled")):
                            self.next_full=time.monotonic()+15
                            await self.run_sync(db,container,source="inbox")
                except Exception as exc:
                    logger.warning("BOSS receipt poll failed (%s)", type(exc).__name__)
        self._recovery = asyncio.create_task(poll())

    def drafts_ready(self):
        return any(task.done() for _,task in self.drafts.values())

    async def prepare_turn(self, cid, key, prepare, defer):
        """The inbox owns model work, never browser access, while the pilot proceeds."""
        old = self.drafts.get(cid)
        if old and key != old[0]:
            self.drafts.pop(cid)
            old[1].cancel()
            await asyncio.gather(old[1], return_exceptions=True)
            old = None
        if not old:
            scope = key[0]
            async def draft():
                async with self._model_slot, get_session_factory()() as db:
                    async def valid():
                        grant = await current_grant(db)
                        row = await db.get(BossConversation, cid, populate_existing=True)
                        cfg = get_boss_autopilot_config(await load_all_settings(db))
                        return bool(grant and grant.id == scope[0] and grant.grant_json == scope[-1]
                                    and row and row.last_msg_hash == scope[-2] and cfg["auto_sync_enabled"]
                                    and (pending_file_request(row) and cfg["auto_send_resume"] if key[3]
                                         else _enabled(row) and cfg["reply_mode"] != "draft_only"))
                    return await prepare(db, valid)
            self.drafts[cid] = key, asyncio.create_task(draft())
        task = self.drafts[cid][1]
        if defer and not task.done():
            return None
        self.drafts.pop(cid)
        return await task

    async def shutdown(self) -> None:
        if self._recovery:
            self._recovery.cancel()
            await asyncio.gather(self._recovery, return_exceptions=True)
        await self.watch.shutdown()
        tasks = [t for _,t in self.drafts.values()]
        self.drafts.clear()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._bg_task is not None and not self._bg_task.done():
            self._bg_task.cancel()
            try:
                await self._bg_task
            except (asyncio.CancelledError, Exception):
                pass
        self._bg_task = None

    async def get_status(
        self,
        session: AsyncSession,
        container: Any,
    ) -> dict[str, Any]:
        settings_map = await load_all_settings(session)
        profile_rows = (await session.execute(select(CandidateProfile))).scalars().all()
        autopilot_cfg = get_boss_autopilot_config(settings_map, profile_rows)
        milestones = await get_boss_milestone_summary(session)
        from app.services import full_inbox

        auto_enabled = autopilot_cfg["auto_sync_enabled"]
        interval_minutes = autopilot_cfg["interval_minutes"]
        next_run_at: str | None = None
        if auto_enabled and hasattr(container.scheduler, "get_next_run_time"):
            next_run_at = container.scheduler.get_next_run_time("boss_incremental_scan")
        return {
            "auto_sync_enabled": auto_enabled,
            "interval_minutes": interval_minutes,
            "last_synced_at": self.last_synced_at.isoformat() if self.last_synced_at else None,
            "next_run_at": next_run_at,
            "is_syncing": self.is_syncing,
            "last_sync_status": self.last_sync_status,
            "last_sync_message": self.last_sync_message,
            **autopilot_cfg,
            **(await full_inbox.status(session)),
            **self.watch.snapshot(auto_enabled),
            "milestones": milestones,
        }

    def should_auto_trigger(
        self,
        container: Any,
        *,
        auto_sync_enabled: bool,
        cooldown_seconds: int = 90,
    ) -> bool:
        if not auto_sync_enabled or self.is_syncing or (self._bg_task and not self._bg_task.done()):
            return False
        browser_ctrl = getattr(container, "browser_control", None)
        if browser_ctrl is not None and getattr(browser_ctrl, "status", "idle") != "idle":
            return False
        if self.last_synced_at is not None:
            elapsed = (datetime.now(timezone.utc) - self.last_synced_at).total_seconds()
            if elapsed < cooldown_seconds:
                return False
        return True

    def trigger_background_sync(
        self,
        container: Any,
        *,
        auto_sync_enabled: bool = True,
        cooldown_seconds: int = 90,
        source: str = "auto",
        process_pending: bool = False,
    ) -> bool:
        """Spawn a non-blocking background Boss sync if eligible; returns True if triggered."""
        if not self.should_auto_trigger(
            container,
            auto_sync_enabled=auto_sync_enabled,
            cooldown_seconds=cooldown_seconds,
        ):
            return False

        async def _runner() -> None:
            factory = get_session_factory()
            try:
                async with factory() as session:
                    await self.run_sync(
                        session,
                        container,
                        source=source,
                        process_pending=process_pending,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Background Boss sync (%s) error: %s", source, exc)

        self._bg_task = asyncio.create_task(_runner())
        return True

    async def run_sync(
        self,
        session: AsyncSession,
        container: Any,
        *,
        source: str = "manual",
        process_pending: bool = False,
        run_autopilot: bool = True,
        max_autopilot_per_sync: int = 5,
        watch_target: WatchTarget | None = None,
    ) -> dict[str, Any]:
        """Execute incremental Boss直聘 conversation scan + long-horizon reply turns, persist updates & emit WS events."""
        if self._lock.locked():
            return {"status": "busy", "message": "BOSS 同步正在进行，请稍后再试。"}
        self.is_syncing = True
        try:
            async with self._lock:
                try:
                    result = await self._sync(
                        session, container, source=source,
                        run_autopilot=run_autopilot and source != "manual",
                        limit=max(1, min(12, max_autopilot_per_sync)),
                        watch_target=watch_target,
                    )
                except Exception as exc:
                    logger.warning("BOSS sync failed (%s)", type(exc).__name__)
                    await session.rollback()
                    result = {"status": "error", "message": "同步出现异常，已停止本轮跟进。"}
                if self.watch.enabled and (not watch_target or self.watch.target is watch_target):
                    if result["status"] in ("blocked", "awaiting_human", "disabled", "error"):
                        await self.watch.stop(container, {
                            "disabled": "off", "error": "fallback",
                        }.get(result["status"], "blocked"))
                self.last_synced_at = datetime.now(timezone.utc)
                self.last_sync_status = result["status"]
                self.last_sync_message = result["message"]
                if result["status"] not in ("blocked", "no_change", "disabled"):
                    await container.notifier.emit(
                        event_type="boss.scan_completed", title="BOSS 会话同步",
                        message=result["message"], payload={**result, "source": source},
                        level="warning" if result["status"] != "ok" else "info",
                        requires_desktop_alert=result["status"] == "awaiting_human",
                    )
                return result
        finally:
            self.is_syncing = False
            self.watch.kick(container)

    async def _sync(
        self, session: AsyncSession, container: Any, *, source: str, run_autopilot: bool, limit: int,
        watch_target: WatchTarget | None = None,
    ) -> dict[str, Any]:
        stats = {
            "changed_count": 0, "auto_replied_count": 0, "needs_human_count": 0,
            "resumes_sent_count": 0, "wechat_actions_count": 0, "llm_tokens_used": 0,
        }

        def finish(status: str, message: str) -> dict[str, Any]:
            return {"status": status, "message": message, **stats}

        cfg = get_boss_autopilot_config(await load_all_settings(session))
        if source != "manual" and not cfg["auto_sync_enabled"]:
            return finish("disabled", "已关闭自动巡检。")
        ctrl = getattr(container, "browser_control", None)
        if source not in ("campaign", "campaign_end") and ctrl and ctrl.status != "idle":
            return finish("busy", "浏览器忙，请稍后重试。")
        campaign = await current_grant(session)
        if not campaign or not grant_matches(campaign):
            return finish("blocked", "没有有效的 BOSS 会话同步授权，试跑不巡检。")
        scope = (campaign.id, campaign.grant_json)
        if watch_target and (
            self.watch.target is not watch_target or not watch_target.accepts_control(container)
            or scope != (watch_target.campaign_id, watch_target.grant)
        ):
            return finish("blocked", "监听授权或窗口已变化。")
        from app.services import boss_receipts as journal
        if source == "receipts" and not watch_target:
            if container.campaign_orchestrator.running_campaign_ids() or ctrl.status != "idle":
                return finish("busy", "等待空闲时复查。")
            scrubber = PIIScrubber.from_profile_rows((await session.scalars(select(CandidateProfile))).all())
            if not await journal.reconcile(session, campaign, container, scrubber):
                return finish("awaiting_human", "请核实登录账号和安全验证。")
            return finish("no_change", "已只读复查到期回执。")
        from app.services import full_inbox
        state = await full_inbox.cursor(session,campaign)
        if state:
            return await full_inbox.run(self,session,container,campaign,state,source,run_autopilot,watch_target,stats)
        # Ignore all unrelated chats, including ambiguous IDs and conversations from prior grants.
        apps = {}
        attachments = {}
        duplicates = set()
        stmt = authorized_applications(campaign).add_columns(JobLead).options(
            load_only(JobLead.external_chat_id, JobLead.job_url, JobLead.delivery_stage, JobLead.evidence_json)
        ).execution_options(populate_existing=True)
        for app, lead in (await session.execute(stmt)).all():
            key = app.external_chat_id
            if not key.strip() or key.startswith("boss_chat_") or app.resume_id != campaign.resume_id:
                continue
            if key in apps:
                duplicates.add(key)
            apps[key] = app
            attachments[key] = resume_delivery_state(lead)
        for key in duplicates:
            apps.pop(key)
        if watch_target:
            apps = {key: apps[key] for key, app_id in watch_target.bindings
                    if key in apps and apps[key].id == app_id}
        if not apps:
            await self.watch.stop(container, "waiting")
            return finish("no_change", "本轮暂无可核实的已投递会话。")
        existing = (await session.scalars(select(BossConversation).where(
            BossConversation.external_chat_id.in_(apps), BossConversation.account_key.in_((campaign.account_key,""))
        ).execution_options(populate_existing=True))).all()
        by_id = {}
        for row in existing:
            if (row.account_key == campaign.account_key and apps[row.external_chat_id].id == row.application_id
                    and row.goal_status not in EXCLUDED_GOALS):
                by_id[row.external_chat_id] = row
            else:
                apps.pop(row.external_chat_id, None)
        if not apps:
            await self.watch.stop(container, "waiting")
            return finish("no_change", "会话与本轮投递不匹配，未执行巡检。")

        granted_replies = json.loads(campaign.strategy_json).get("auto_reply") is True
        can_reply = (
            run_autopilot and cfg["auto_sync_enabled"] and cfg["reply_mode"] != "draft_only"
            and granted_replies
        )
        requested_files = (
            run_autopilot and cfg["auto_sync_enabled"] and cfg["auto_send_resume"]
            and cfg["reply_mode"] == "draft_only" and resume_only_granted(campaign)
        )
        watch_page = None
        if watch_target:
            # The pinned read verifies account + document in-page. Do not navigate an
            # identity tab for a DOM hint. A reply still passes all normal write gates.
            if (not await still_authorized(watch_target) or self.watch.target is not watch_target
                    or not watch_target.accepts_control(container)):
                return finish("blocked", "监听范围已变化。")
            watch_page = (watch_target.space, watch_target.page, watch_target.account)
        else:
            active = await authorized_campaign(session, container)
            if not active or scope != (active.id, active.grant_json):
                return finish("blocked", "当前登录账号与本次授权不一致或授权已失效。")
            # An ordinary scan replaces the document pin, even if the URL is unchanged.
            if self.watch.target:
                await self.watch.stop(container, "waiting")
        if source != "manual" and not (await load_all_settings(session)).get("boss_auto_sync_enabled"):
            return finish("disabled", "已关闭自动巡检。")
        scan_args = dict(
            known_msg_hashes={key: c.last_msg_hash for key, c in by_id.items() if c.last_msg_hash},
            db_session=session, task_id=campaign.id, max_conversations=max(150, len(apps)),
            chat_ids=list(apps), watch_page=watch_page,
        )
        if watch_target:
            scan = await self.watch.readback(container, watch_target, **scan_args)
            if scan is None:
                return finish("blocked", "监听范围已改变，已取消读取。")
        else:
            scan = await container.boss_adapter.scan_conversations(**scan_args)
        if scan.status == "awaiting_human":
            return finish("awaiting_human", "BOSS 需要登录或验证，已停止本轮巡检。")
        if scan.status == "blocked":
            return finish("blocked", "原账号或聊天页无法核实，已停止监听。")
        if scan.status not in ("ok", "no_change"):
            return finish("error", "BOSS 会话读取失败，未使用历史记录发送。")
        if self.watch.enabled and cfg["auto_sync_enabled"]:
            checked = watch_target or WatchTarget(
                scope[0], scope[1], campaign.account_key, scan.space_id or 0, scan.page_label or "",
                tuple(sorted((key, app.id) for key, app in apps.items())),
            )
            if (not await still_authorized(checked) or not checked.accepts_control(container)
                    or watch_target and ((scan.space_id, scan.page_label) != watch_page[:2]
                                         or self.watch.target is not watch_target)):
                return finish("blocked", "已放弃过期的聊天页数据。")

        stats["llm_tokens_used"] += scan.llm_tokens_used
        scrubber = PIIScrubber.from_profile_rows((await session.scalars(select(CandidateProfile))).all())
        urgent = []
        updated = set()
        for item in scan.conversations:
            key = item.external_chat_id
            app = apps.get(key)
            if not app:
                continue
            row = by_id.get(key)
            if row is not None and row.next_action == "verify_delivery":
                # Do not overwrite a pending receipt or miss a time-sensitive invitation.
                if reason := handoff_signal(item.last_message_preview):
                    urgent.append((row, reason))
                continue
            if row is not None and (not item.changed or item.last_msg_hash and item.last_msg_hash == row.last_msg_hash):
                continue
            if row is not None and granted_replies and row.goal_status in ("active","screening_qa","resume_requested") and not row.handoff_reason:
                # Explicit pauses/interview handoffs are latched outside the active states.
                if json.loads(campaign.grant_json).get("intern_answers") is True:
                    row.autopilot_enabled = True
            if row is None:
                row = BossConversation(
                    application_id=app.id, account_key=campaign.account_key, external_chat_id=key,
                    company_name=app.company_name, job_title=app.job_title,
                    hr_name=scrubber.mask_text(item.hr_name), goal_status="active",
                    autopilot_enabled=granted_replies,
                )
                by_id[key] = row
                session.add(row)
            row.last_message_sender = item.last_message_sender
            row.last_message_preview = _clean(item.last_message_preview, scrubber)
            row.last_msg_hash = item.last_msg_hash
            row.suggested_reply = ""
            updated.add(key)
            if not row.interview_scheduled:
                row.status_enum = item.status_enum
            if item.last_message_sender == "me":
                if _enabled(row):
                    row.next_action = "await_hr"
                    row.needs_attention = False
                continue
            row.needs_attention = True
            reason = handoff_signal(item.last_message_preview)
            if reason:
                urgent.append((row, reason))
            elif granted_replies and _enabled(row) and item.last_message_sender in ("hr", "unknown", "system"):
                row.next_action = "inspect"
            elif not granted_replies and row.next_action in ("await_hr", "inspect"):
                # A new inbound invalidates an old "wait" without queuing a
                # general reply if the user enables that mode in the future.
                row.next_action = ""
        # Outreach and inbox scans commit separately. Reconcile receipts even on an
        # unchanged sidebar, without treating a note about permission as delivery.
        for key, row in by_id.items():
            if attachments[key] == "sent" and not row.resume_sent:
                row.resume_sent = True
                updated.add(key)
            elif (attachments[key] == "uncertain" and not row.resume_sent
                  and not await journal.locked(session, campaign.account_key, key)):
                urgent.append((row, "此前附件发送结果不明，不会自动补发，请本人在 BOSS 核对。"))
        stats["changed_count"] = len(updated)
        await session.commit()
        if updated and self.watch.enabled:
            await container.notifier.ws_hub.broadcast(NotificationEvent(
                event_type="boss.inbox_updated", title="BOSS 收件箱", message="会话列表已更新。",
                payload={"changed_count": len(updated)},
            ))

        # Handoffs precede the model queue and are never subject to its per-cycle cap.
        for row in by_id.values():
            if (row.next_action == "verify_delivery"
                    and not await journal.locked(session, campaign.account_key, row.external_chat_id)):
                urgent.append((row, "上次发送中断，结果不明，请本人检查 BOSS。"))
        for row, reason in urgent:
            await session.refresh(row)
            if row.goal_status not in ("paused_by_user", "needs_human"):
                await require_human(session, container, row, reason)
                stats["needs_human_count"] += int(row.goal_status == "needs_human")

        if self.watch.enabled and cfg["auto_sync_enabled"]:
            # Start the next passive wait before any slower model calls. A new
            # hint is queued behind this sync, never processed concurrently.
            eligible = tuple(sorted((key, app.id) for key, app in apps.items()
                                    if key not in by_id or by_id[key].goal_status not in EXCLUDED_GOALS))
            if not watch_target or self.watch.target is watch_target:
                await self.watch.bind(container, WatchTarget(
                    scope[0], scope[1], campaign.account_key, scan.space_id or 0, scan.page_label or "", eligible,
                ))
        if self.drafts and not (can_reply or requested_files) and source != "manual":
            for _, task in self.drafts.values():
                task.cancel()
            await asyncio.gather(*(task for _,task in self.drafts.values()), return_exceptions=True)
            self.drafts.clear()
        if (can_reply or requested_files) and await journal.streak(session, campaign.account_key) >= 20:
            return finish("blocked", "连续 20 岗未确认发出，已暂停全局外发。")
        if can_reply or requested_files:
            # Pending rows can outlive a scan cap or cooldown. A live fetch is still mandatory.
            # A newly approved attachment grant may also cover a still-unanswered
            # request first seen by a read-only poll, even on an unchanged sidebar.
            pending = [
                r for key, r in by_id.items() if (not watch_target or key in updated)
                and (pending_file_request(r) if requested_files else _enabled(r) and r.next_action == "inspect")
            ]
            if not watch_target:
                for cid in set(self.drafts) - {r.id for r in pending}:
                    _, task = self.drafts.pop(cid)
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            pending.sort(key=lambda r: r.updated_at.isoformat() if r.updated_at else "")
            for row in pending[:limit]:
                res = await process_conversation_autopilot_turn(
                    session, conv=row, container=container, execute_actions=True, space_id=scan.space_id,
                    watch_page=watch_page, resume_request_only=requested_files,
                    defer_model=source == "campaign" and self.watch.enabled,
                )
                if requested_files and row.resume_sent and row.external_chat_id not in updated:
                    # An unchanged sidebar can hide a manual attachment delivery.
                    # Report the reconciliation without counting it as a new send.
                    stats["changed_count"] += 1
                stats["llm_tokens_used"] += res["llm_tokens_used"]
                if res["status"] == "awaiting_human":
                    await self.watch.stop(container, "blocked")
                    return finish("awaiting_human", "BOSS 需要本人验证，已停止本轮巡检。")
                if res["status"] == "blocked" and watch_target:
                    target = self.watch.target
                    if target and row.external_chat_id in dict(target.bindings):
                        await self.watch.stop(container, "blocked")
                        return finish("blocked", "当前账号或跟进权限已改变，待重新核实。")
                if res["goal_status"] in EXCLUDED_GOALS:
                    await self.watch.exclude(container, row.external_chat_id)
                if res["goal_status"] == "needs_human":
                    stats["needs_human_count"] += 1
                if res["executed_actions"]:
                    stats["auto_replied_count"] += 1
                    if "send_resume" in res["executed_actions"]:
                        stats["resumes_sent_count"] += 1

        if not any(stats.values()):
            return finish("no_change", "暂无新消息。")
        return finish("ok", f"同步 {stats['changed_count']} 条更新，已跟进 {stats['auto_replied_count']} 条，"
                            f"{stats['needs_human_count']} 条待本人处理。")
