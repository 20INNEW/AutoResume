"""Authorized BOSS campaign runner and read-only queue. Legacy filter helpers are not used for dispatch."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone, timedelta
from uuid import uuid4
import time

from fastapi import HTTPException

import json
import logging
import re
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.contracts import BossApplyResult, CampaignStrategy, MassApplyProgressEvent
from app.db.init_db import load_all_settings, save_settings
from app.db.models import ApplyCampaign, BossQuotaDay, CandidateProfile, JobLead, Resume
from app.services import boss_policy as policy
from app.services import boss_selection as selection
from app.services import boss_receipts as journal
from app.db.session import get_session_factory
from app.llm.budget_guard import BudgetExceededError
from app.llm.pii_scrubber import PIIScrubber
from app.services.chat_service import (
    append_chat_message,
    get_active_campaign,
    normalize_strategy,
    serialize_campaign,
)
from app.services.progress_service import (
    serialize_application_with_template,
)

logger = logging.getLogger(__name__)

_SALARY_RANGE_RE = re.compile(r"(\d{1,3})\s*[kK千]?\s*[-~至]\s*(\d{1,3})\s*[kK千]")
_SINGLE_SALARY_RE = re.compile(r"(\d{1,3})\s*[kK千]")
_DAILY_RANGE_RE = re.compile(r"(\d{2,4})\s*(?:元)?\s*[-~至]\s*(\d{2,4})\s*(?:元)?\s*(?:/|每)?\s*(?:天|日)")
_DAILY_SINGLE_RE = re.compile(r"(\d{2,4})\s*(?:元)?\s*(?:/|每)\s*(?:天|日)|日薪\s*(\d{2,4})")

COMPANY_SIZE_LABELS: dict[str, str] = {
    "big": "大厂",
    "mid": "中厂",
    "small": "小厂",
    "startup": "初创",
}


def normalize_company_size_label(size_code: str) -> str:
    return COMPANY_SIZE_LABELS.get((size_code or "").strip().lower(), "")


def parse_salary_upper_k(salary_text: str) -> int | None:
    """Extract upper monthly salary in K RMB if present (e.g. '25k-40k·16薪' -> 40)."""
    text = (salary_text or "").strip()
    if not text:
        return None
    m = _SALARY_RANGE_RE.search(text)
    if m:
        return int(m.group(2))
    m2 = _SINGLE_SALARY_RE.search(text)
    if m2:
        return int(m2.group(1))
    return None


def parse_daily_salary_range(salary_text: str) -> tuple[int | None, int | None, bool]:
    """Parse internship daily salary range -> (low_daily, high_daily, is_negotiable).

    Handles '200-300元/天', '350/天', '300元/日', intern monthly '4-6K' (~182-273/day),
    and '面议'/'薪资面议'.
    """
    text = (salary_text or "").strip()
    if not text or any(k in text for k in ("面议", "待定", "不限")):
        return None, None, True

    m_range = _DAILY_RANGE_RE.search(text)
    if m_range:
        lo, hi = int(m_range.group(1)), int(m_range.group(2))
        if lo > hi:
            lo, hi = hi, lo
        return lo, hi, False

    m_single = _DAILY_SINGLE_RE.search(text)
    if m_single:
        val_str = m_single.group(1) or m_single.group(2)
        if val_str:
            val = int(val_str)
            return val, val, False

    # Intern monthly salary like '4-6K' (< 12K/month) -> convert to approximate daily wage (/22 workdays)
    m_k_range = _SALARY_RANGE_RE.search(text)
    if m_k_range:
        lo_k, hi_k = int(m_k_range.group(1)), int(m_k_range.group(2))
        if lo_k > hi_k:
            lo_k, hi_k = hi_k, lo_k
        if hi_k <= 12:
            return round(lo_k * 1000 / 22), round(hi_k * 1000 / 22), False

    m_k_single = _SINGLE_SALARY_RE.search(text)
    if m_k_single:
        val_k = int(m_k_single.group(1))
        if val_k <= 12:
            d = round(val_k * 1000 / 22)
            return d, d, False

    return None, None, True


def evaluate_lead_against_strategy(
    lead: JobLead,
    strategy: CampaignStrategy,
) -> tuple[bool, str]:
    """Evaluate one JobLead against full CampaignStrategy; returns (accepted, skip_reason)."""
    excluded = [kw.strip().lower() for kw in strategy.excluded_keywords if kw.strip()]
    target_cities = [c.strip() for c in strategy.target_cities if c.strip() and c.strip() != "全国"]
    excluded_cities = [c.strip() for c in getattr(strategy, "excluded_cities", []) if c and c.strip()]
    allowed_sizes = {s.strip().lower() for s in (strategy.company_sizes or []) if s.strip()}

    haystack = f"{lead.company_name} {lead.job_title} {lead.jd_text} {lead.industry}".lower()
    for kw in excluded:
        if kw in haystack:
            return False, f"命中排除词：{kw}"

    lead_size = (getattr(lead, "company_size", "") or "").strip().lower()
    if allowed_sizes and lead_size and lead_size not in allowed_sizes:
        return False, f"公司规模（{normalize_company_size_label(lead_size) or lead_size}）不在目标范围"

    if excluded_cities and lead.city:
        for ec in excluded_cities:
            if ec in lead.city:
                return False, f"城市「{lead.city}」属于已排除地区（{ec}）"

    if target_cities and lead.city:
        if not any(city in lead.city for city in target_cities) and "全国" not in lead.city:
            return False, f"城市「{lead.city}」不在目标范围"

    if strategy.salary_min_daily is not None:
        _lo, hi_daily, is_neg = parse_daily_salary_range(lead.salary_range)
        if is_neg:
            if not strategy.allow_negotiable_salary:
                return False, "薪资面议（未开启面议保留）"
        elif hi_daily is not None and hi_daily < strategy.salary_min_daily:
            return False, f"日薪 {lead.salary_range} 低于期望 {strategy.salary_min_daily} 元/天"

    if strategy.salary_min_k is not None:
        upper = parse_salary_upper_k(lead.salary_range)
        is_neg_m = not (lead.salary_range or "").strip() or "面议" in (lead.salary_range or "")
        if is_neg_m:
            if not strategy.allow_negotiable_salary:
                return False, "薪资面议（未开启面议保留）"
        elif upper is not None and upper < strategy.salary_min_k:
            return False, f"月薪 {lead.salary_range} 低于期望 {strategy.salary_min_k}k"

    min_score = int(getattr(strategy, "min_match_score", 60) or 0)
    if min_score > 0 and lead.match_score and float(lead.match_score) < min_score:
        return False, f"JD 匹配度 {int(round(float(lead.match_score)))}% 低于门槛 {min_score}%"

    return True, ""


def filter_and_rank_leads(
    leads: list[JobLead],
    strategy: CampaignStrategy,
) -> tuple[list[JobLead], int]:
    """Filter discovered leads against CampaignStrategy and sort priority companies first.

    Returns `(accepted_leads, skipped_count)` and stamps `skip_reason` on skipped leads.
    """
    priorities = [c.strip().lower() for c in strategy.priority_companies if c.strip()]

    accepted: list[JobLead] = []
    skipped = 0

    for lead in leads:
        ok, reason = evaluate_lead_against_strategy(lead, strategy)
        if not ok:
            lead.skip_reason = reason
            skipped += 1
            continue
        accepted.append(lead)

    prefer_small_mid = bool(getattr(strategy, "prefer_small_mid_first", True))

    def _sort_key(item: JobLead) -> tuple[int, int, float]:
        comp_lower = (item.company_name or "").lower()
        is_priority = 1 if any(p in comp_lower for p in priorities) else 0
        size_code = (getattr(item, "company_size", "") or "").strip().lower()
        size_boost = 1 if (prefer_small_mid and size_code in ("startup", "small", "mid")) else 0
        return (is_priority, size_boost, float(item.match_score or 0.0))

    accepted.sort(key=_sort_key, reverse=True)
    return accepted, skipped


def map_lead_queue_status(approval_status: str) -> str:
    """Normalize JobLead.approval_status into queue status (applying|applied|skipped|failed)."""
    s = (approval_status or "").strip().lower()
    if s == "applied":
        return "applied"
    if s in ("skipped", "rejected"):
        return "skipped"
    if s == "failed":
        return "failed"
    return "applying" if s == "applying" else "discovered"


def serialize_queue_item(lead: JobLead) -> dict[str, Any]:
    """Serialize a JobLead row for GET /api/campaigns/queue and WS campaign_queue_updated."""
    size_code = (getattr(lead, "company_size", "") or "").strip().lower()
    jd_clean = " ".join((lead.jd_text or "").split())
    unverified = lead.channel == "boss" and not lead.account_key and lead.approval_status == "applied"
    return {
        "id": lead.id,
        "campaign_id": getattr(lead, "campaign_id", None),
        "company_name": lead.company_name,
        "company_size": size_code,
        "company_size_label": normalize_company_size_label(size_code),
        "industry": lead.industry,
        "job_title": lead.job_title,
        "city": lead.city,
        "salary_range": lead.salary_range,
        "channel": lead.channel,
        "match_score": round(float(lead.match_score or 0.0), 1),
        "jd_snippet": jd_clean[:180],
        "job_url": lead.job_url,
        "status": "failed" if unverified else map_lead_queue_status(lead.approval_status),
        "agent_status": selection.STATES.get(lead.approval_status),
        "can_request_agent": selection.selectable(lead),
        "delivery_stage": "uncertain" if unverified else lead.delivery_stage,
        "cost_rmb": round(lead.cost_rmb or 0, 6),
        "external_chat_id": lead.external_chat_id,
        "match_reason": lead.match_reason,
        "attachment_note": lead.attachment_note or "",
        "dry_run": lead.dry_run,
        "skip_reason": "历史记录，没有可核实的发送凭证" if unverified else lead.skip_reason or "",
        "updated_at": (lead.updated_at or lead.discovered_at).isoformat()
        if (lead.updated_at or lead.discovered_at)
        else None,
    }


async def get_campaign_queue(
    session: AsyncSession,
    *,
    campaign_id: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Return live mass-apply queue summary and detailed evaluated job items."""
    stmt = select(JobLead).where(JobLead.channel == "boss").order_by(desc(JobLead.updated_at), desc(JobLead.discovered_at))
    if campaign_id:
        stmt = stmt.where(JobLead.campaign_id == campaign_id)
    rows = (await session.execute(stmt)).scalars().all()

    summary = {"total": len(rows), "applying": 0, "applied": 0, "skipped": 0, "failed": 0}
    serialized_all: list[dict[str, Any]] = []
    for row in rows:
        item = serialize_queue_item(row)
        st = item["status"]
        if st in summary:
            summary[st] += 1
        serialized_all.append(item)

    filter_st = (status or "all").strip().lower()
    if filter_st and filter_st != "all":
        filtered_items = [it for it in serialized_all if it["status"] == filter_st]
    else:
        filtered_items = serialized_all

    return {
        "campaign_id": campaign_id,
        "summary": summary,
        "items": filtered_items[:max(1, min(500, limit))],
    }


async def emit_campaign_queue_update(
    session: AsyncSession,
    container: Any,
    *,
    campaign_id: str | None,
    latest_lead: JobLead | None = None,
    pii_scrubber: PIIScrubber | None = None,
) -> None:
    """Broadcast live `campaign_queue_updated` WS event with latest summary & changed item."""
    counts = (await session.execute(
        select(JobLead.approval_status, func.count(JobLead.id))
        .where(JobLead.channel == "boss", JobLead.campaign_id == campaign_id)
        .group_by(JobLead.approval_status)
    )).all()
    summary = {"total": 0, "applying": 0, "applied": 0, "skipped": 0, "failed": 0}
    for status, count in counts:
        summary["total"] += count
        key = map_lead_queue_status(status)
        if key in summary:
            summary[key] += count
    latest_item = serialize_queue_item(latest_lead) if latest_lead is not None else None
    if latest_item:
        task = await session.get(selection.Handpick, latest_lead.id)
        if task:
            latest_item.update(task_id=task.lead_id, version=task.version, state=task.state)
    msg = (
        f"{latest_item['company_name']} · {latest_item['job_title']} ({latest_item['status']})"
        if latest_item
        else f"队列已更新（共 {summary['total']} 条）"
    )
    await container.notifier.emit(
        event_type="campaign_queue_updated",
        title="海投队列明细更新",
        message=msg,
        level="info",
        payload={
            "campaign_id": campaign_id,
            "summary": summary,
            "latest_item": latest_item,
        },
        pii_scrubber=pii_scrubber,
    )


async def retry_apply_queue_lead(session: AsyncSession, *, job_lead_id: str, container: Any) -> dict[str, Any]:
    """Legacy retries must not skip fresh AI review, authorization or quota."""
    raise HTTPException(409, "补投需重新核对策略并由 AI 重新评估；不允许直接发送。")


async def _load_scrubber(session: AsyncSession) -> PIIScrubber:
    rows = (await session.execute(select(CandidateProfile))).scalars().all()
    return PIIScrubber.from_profile_rows(rows, auto_detect_regex=True)


class CampaignOrchestrator:
    """One local owner for new contacts. The independent inbox can outlive a run."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._cancel_flags: dict[str, bool] = {}
        self._launch_lock = asyncio.Lock()
        self._stop_epoch = 0
        self.verified_key = ""

    def cancel(self, campaign_id: str) -> None:
        self._cancel_flags[campaign_id] = True
        self.invalidate_pending_launches()

    def invalidate_pending_launches(self) -> None:
        self._stop_epoch += 1

    def running_campaign_ids(self) -> list[str]:
        return [cid for cid, task in list(self._tasks.items()) if task is not None and not task.done()]

    def is_running(self, campaign_id: str) -> bool:
        task = self._tasks.get(campaign_id)
        return task is not None and not task.done()

    def is_cancelled(self, campaign_id: str) -> bool:
        return bool(self._cancel_flags.get(campaign_id, False))

    async def shutdown(self) -> None:
        for cid in list(self._cancel_flags):
            self._cancel_flags[cid] = True
        pending = [task for task in list(self._tasks.values()) if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()

    async def launch_campaign(
        self, session: AsyncSession, *, campaign_id: str, container: Any,
        strategy_override: dict[str, Any] | None = None, confirmed: bool = False,
        confirmation_token: str = "", dry_run: bool = False, run_inline: bool = False,
        routine_replies: bool | None = None, resume_on_request: bool | None = None, attachment_name: str | None = None,
    ) -> dict[str, Any]:
        """Confirm the exact reviewed revision, never an inline strategy supplied at launch."""
        epoch = self._stop_epoch
        async with self._launch_lock:
            campaign = await session.get(ApplyCampaign, campaign_id, populate_existing=True)
            if campaign is None:
                raise KeyError(campaign_id)
            if strategy_override is not None:
                raise HTTPException(409, "请先保存策略，核对最新方案后再确认。")
            latest = await get_active_campaign(session)
            if not latest or latest.id != campaign_id or campaign.authorization_status == "stopped":
                raise HTTPException(409, "此方案已过期或已停止，请保存最新方案后重新核对。")
            if self.running_campaign_ids() or campaign.status == "running" or container.boss_sync.is_syncing:
                raise HTTPException(409, "当前任务或会话巡检尚未结束，请稍后再试。")
            if container.browser_control.status != "idle":
                raise HTTPException(409, "浏览器忙或正在人工接管。")
            current = await policy.current_grant(session)
            if current and (dry_run or current.id != campaign_id):
                raise HTTPException(409, "请先停止当前托管。")
            try:
                raw = json.loads(campaign.strategy_json)
                strategy = normalize_strategy(raw)
            except (TypeError, ValueError):
                raise HTTPException(409, "策略无效，请重新保存。")
            state = policy.campaign_state(campaign, strategy)
            if not dry_run and (confirmed is not True or confirmation_token != state["confirmation_token"]):
                raise HTTPException(409, "必须核对最新的 BOSS 策略并明确确认启动。")
            # The confirmation dialog may change just this permission on the
            # same plan. Keep its application bindings, quota and ledger.
            if routine_replies is not None:
                if dry_run or type(routine_replies) is not bool:
                    raise HTTPException(409, "试跑不能更改会话权限。")
                strategy["auto_reply"] = routine_replies
            if resume_on_request is not None:
                if type(resume_on_request) is not bool or dry_run:
                    raise HTTPException(409, "只读试跑不能更改按需发送权限。")
                strategy["auto_send_resume"] = resume_on_request
            if not dry_run and raw.get("channels") != ["boss"]:
                raise HTTPException(409, "请重新保存并核对仅限 BOSS 的策略。")
            if not dry_run and strategy.get("boss_greeting_mode") == "boss_default":
                raise HTTPException(409, "请改用 AI 定制招呼，不能使用平台的默认模板。")
            required = policy.campaign_state(campaign, {**strategy, "preferences_reviewed": True}) if dry_run else state
            if required["missing_fields"]:
                raise HTTPException(409, "请先补全：" + "、".join(required["missing_fields"]))
            resume = await session.get(Resume, campaign.resume_id)
            if not resume or not (resume.raw_text or "").strip():
                raise HTTPException(409, "请先上传可提取文字的简历。")
            attach = not dry_run and strategy.get("send_resume_on_match") is True
            if attach and (raw.get("send_resume_on_match") is not True or not resume.file_name.strip()
                           or any(c in resume.file_name for c in ("/", "\\", "\n", "\r"))):
                raise HTTPException(409, "请核对本次简历的原文件名及 BOSS 上的指定附件，或关闭匹配后主动发附件。")
            request_only = not dry_run and strategy["auto_send_resume"] and not strategy["auto_reply"]
            if request_only or resume_on_request is True:
                name = resume.file_name
                if (resume_on_request is not True or not name or attachment_name != name
                        or name != name.strip() or name in {".", ".."}
                        or any(c in name for c in ("/", "\\", ":", "\0", "\n", "\r"))):
                    raise HTTPException(409, "请在确认窗口核对本次简历文件名，再授权 HR 索要时发送。")
            if not container.gateway.is_configured:
                raise HTTPException(409, "请先配置 DeepSeek；未启动任何投递。")
            day = policy.today()
            await container.gateway.budget_guard.check_budget(
                session, task_id=self._task_id(campaign_id, day, dry_run)
            )
            ok, _ = await container.check_ego_available(refresh=True)
            if not ok:
                raise HTTPException(409, "请先启动 Ego Lite 并登录 BOSS。")
            key = "" if dry_run else await policy.account_identity(container)
            if not dry_run and not key:
                raise HTTPException(409, "无法核验 BOSS 登录账号。请在浏览器完成登录或验证，再重新确认。")
            if campaign.account_key and campaign.account_key != key and not dry_run:
                raise HTTPException(409, "登录账号与此方案不一致，请切回原账号或新建方案。")
            if not dry_run:
                self.verified_key = key
            # Resuming the identical paused plan is not a new inbox mandate.
            # Keep its day-scoped identity only while the independent grant is
            # still live and every permission matches the confirmed launch.
            grant_terms = {
                "resume_id": campaign.resume_id, "strategy": strategy, "account_key": key,
                "attachment_name": resume.file_name if attach or request_only or resume_on_request else "",
                "resume_request_only": request_only, "intern_answers": routine_replies is True,
            }
            approval_id = str(uuid4())
            if (not dry_run and current is campaign and campaign.status == "paused"
                    and campaign.authorization_status == "paused" and campaign.authorized_day == day):
                from app.services import full_inbox
                inbox = await full_inbox.cursor(session, campaign)
                if (full_inbox.live(inbox) and inbox.attachment == grant_terms["attachment_name"]
                        and json.loads(campaign.grant_json) == dict(grant_terms, approval_id=inbox.approval)):
                    config = await load_all_settings(session)
                    if (config.get("boss_auto_sync_enabled") is True and config.get("boss_reply_mode") == "full_auto"
                            and config.get("boss_auto_send_resume") == strategy["auto_send_resume"]):
                        approval_id = inbox.approval
            if (epoch != self._stop_epoch or container.browser_control.status != "idle"
                    or day != policy.today() or container.boss_sync.is_syncing):
                raise HTTPException(409, "启动已取消或状态已变化，请重新核对。")
            campaign.status = "running"
            campaign.authorization_status = "none" if dry_run else "active"
            campaign.authorized_day = "" if dry_run else day
            campaign.dry_run = dry_run
            campaign.account_key = key
            campaign.strategy_json = json.dumps(strategy, ensure_ascii=False)
            campaign.grant_json = "" if dry_run else json.dumps({
                "approval_id": approval_id, **grant_terms,
            }, ensure_ascii=False)
            campaign.last_run_day = day
            campaign.next_retry_at = None
            campaign.summary_log = "只读试跑：仅评估岗位，不开聊。" if dry_run else "BOSS 方案已确认，优先处理现有会话。"
            campaign.applied_count = campaign.skipped_count = campaign.failed_count = campaign.discovered_count = 0
            if dry_run:
                await session.commit()
            else:
                # Persist grant and the most restrictive compatible reply mode atomically.
                config = await save_settings(session, {
                    "boss_auto_sync_enabled": True,
                    "boss_reply_mode": "full_auto" if strategy["auto_reply"] else "draft_only",
                    "boss_auto_send_resume": strategy["auto_send_resume"],
                    "boss_auto_exchange_wechat": False, "boss_auto_schedule_interview": False,
                })
                if container.scheduler.get_jobs_status():
                    container.scheduler.configure_jobs(config)
            await session.refresh(campaign)
            if epoch != self._stop_epoch or campaign.status != "running":
                if campaign.status == "running":
                    await policy.stop_campaign(session, container, campaign_id)
                raise HTTPException(409, "启动已取消。")
            self._cancel_flags[campaign_id] = False
            data = serialize_campaign(campaign)
            await container.notifier.emit(event_type="campaign_progress", title="只读试跑" if dry_run else "BOSS 托管已确认",
                                          message=campaign.summary_log, level="info", payload=data)
            if not run_inline:
                self._start(campaign_id, container)
                return data
        await self._execute_campaign(campaign_id, container)
        await session.refresh(campaign)
        return serialize_campaign(campaign)

    @staticmethod
    def _task_id(cid: str, day: str, dry_run: bool) -> str:
        return f"boss:{cid}:{day}:{'trial' if dry_run else 'apply'}"

    def _start(self, cid: str, container: Any, *, selected_only: bool = False) -> None:
        self._tasks[cid] = asyncio.create_task(
            self._execute_campaign(cid, container, selected_only=selected_only)
        )

    async def request_agent(
        self, session: AsyncSession, *, container: Any, campaign_id: str, job_lead_id: str, updated_at: str,
    ) -> dict[str, Any]:
        """Express interest in one recorded job. The browser remains owned by the campaign."""
        async with self._launch_lock:
            row = await policy.current_grant(session)
            if not row or row.id != campaign_id or self.is_cancelled(campaign_id):
                raise HTTPException(409, "本轮未授权或已停止，请先核对投递方案。")
            state = await selection.enqueue(session, row, job_lead_id, updated_at)
            # The active pilot picks this up between jobs. If it ended while the
            # click was in flight, start only the selected job, not a new search.
            await session.refresh(row)
            if (row.status == "completed" and row.authorization_status == "active"
                    and not self.running_campaign_ids() and not container.boss_sync.is_syncing
                    and container.browser_control.status == "idle"):
                row.status = "running"
                await session.commit()
                self._start(row.id, container, selected_only=True)
            return {"queued": True, "agent_status": state, "task_id": job_lead_id}

    async def tick(self, container: Any) -> None:
        """Check durable grants, including interrupted work; never recreate an expired one."""
        async with self._launch_lock:
            if self.running_campaign_ids() or container.browser_control.status != "idle" or container.boss_sync.is_syncing:
                return
            async with get_session_factory()() as session:
                row = await policy.current_grant(session)
                if not row or row.authorization_status != "active" or not policy.grant_matches(row):
                    return
                day = policy.today()
                strategy = json.loads(row.strategy_json)
                if day != row.authorized_day and not strategy["repeat_daily"]:
                    return
                selected_only = (row.last_run_day == day and row.status == "completed"
                                 and await selection.waiting(session, row))
                if row.last_run_day == day and row.status != "running" and not selected_only:
                    if not row.next_retry_at or row.next_retry_at.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc):
                        return
                if row.last_run_day != day:
                    await selection.release(session, row.id, "单岗请求已过期，未跨日执行。")
                    row.applied_count = row.discovered_count = row.skipped_count = row.failed_count = 0
                row.last_run_day = day
                if not selected_only:
                    row.next_retry_at = None
                row.status = "running"
                await session.commit()
                self._cancel_flags[row.id] = False
                self._start(row.id, container, selected_only=selected_only)

    async def pause_campaign(
        self,
        session: AsyncSession,
        *,
        campaign_id: str,
        container: Any,
        reason: str = "已手动暂停新增投递。已有会话仍按原授权跟进。",
    ) -> dict[str, Any]:
        """Signal running campaign to halt cleanly after current step."""
        campaign = await session.get(ApplyCampaign, campaign_id, populate_existing=True)
        if campaign is None:
            raise KeyError(f"Campaign '{campaign_id}' not found.")

        self.cancel(campaign.id)
        await selection.release(session, campaign.id, "投递已暂停，单岗任务已取消。")
        if campaign.authorization_status == "active":
            campaign.authorization_status = "paused"
        campaign.next_retry_at = None
        if campaign.status == "running" or campaign.authorization_status == "paused":
            campaign.status = "paused"
        if campaign.summary_log.strip().rsplit("\n", 1)[-1] != reason.strip():
            campaign.summary_log = (campaign.summary_log + "\n" + reason).strip()
        await session.commit()
        await session.refresh(campaign)

        # Unblock any campaign coroutine parked on `browser_control.wait_if_paused()` so it exits
        # cleanly instead of deadlocking forever (preserve `handed_off` if user just took over).
        browser_ctrl = getattr(container, "browser_control", None)
        if browser_ctrl is not None and browser_ctrl.campaign_id == campaign.id:
            if browser_ctrl.status == "paused":
                await browser_ctrl.request_stop(message=reason)

        serialized = serialize_campaign(campaign)
        await container.notifier.emit(
            event_type="campaign_progress",
            title="只读试跑已暂停" if campaign.dry_run else "已暂停新增投递",
            message=reason,
            level="warning",
            payload=serialized,
        )
        return serialized

    async def _emit_hitl_pause(
        self,
        session: AsyncSession,
        *,
        campaign: ApplyCampaign,
        container: Any,
        scrubber: PIIScrubber,
        hitl_type: str,
        reason: str,
        company_name: str = "",
        url: str = "",
        space_id: int | str | None = None,
        missing_fields: list[dict[str, Any]] | None = None,
    ) -> None:
        from app.api.deps import create_agent_task

        task_status = "awaiting_missing_field" if missing_fields else "awaiting_human"
        task = await create_agent_task(
            session,
            task_type="campaign_mass_apply",
            title=f"{company_name or '自动投递'} · {'待补充必填字段' if missing_fields else '需人工接管'}",
            status=task_status,
            stage="hitl_gate",
            ego_space_id=space_id,
            related_entity_id=campaign.id,
            hitl_reason=reason,
            hitl_type=hitl_type,
            missing_fields=missing_fields,
            metadata={"campaign_id": campaign.id, "company_name": company_name, "url": url},
            pii_scrubber=scrubber,
        )

        await session.refresh(campaign)
        if campaign.authorization_status == "stopped":
            return
        await selection.release(session, campaign.id, "需人工接管，单岗任务已取消。")
        if campaign.authorization_status == "active":
            campaign.authorization_status = "paused"
        campaign.status = "paused"
        campaign.summary_log = (
            campaign.summary_log + f"\n[人工接管] {company_name or '流程'}：{scrubber.mask_text(reason)}"
        ).strip()
        await session.commit()
        await session.refresh(campaign)

        hitl_payload = {
            "task_id": task.id,
            "campaign_id": campaign.id,
            "hitl_type": hitl_type,
            "reason": scrubber.mask_text(reason),
            "company_name": company_name,
            "url": url,
            "missing_fields": missing_fields or [],
        }
        await append_chat_message(
            session,
            role="assistant",
            content=f"海投在「{company_name or '当前站点'}」暂停，需要你协助处理：{scrubber.mask_text(reason)}",
            card_type="hitl_request",
            card_payload=hitl_payload,
            notifier=container.notifier,
            pii_scrubber=scrubber,
        )
        await container.notifier.emit(
            event_type="hitl_required",
            title=f"{company_name or 'AutoResume'} 需要人工接管",
            message=scrubber.mask_text(reason),
            level="warning",
            payload=hitl_payload,
            requires_desktop_alert=True,
            pii_scrubber=scrubber,
        )
        await container.notifier.emit(
            event_type="campaign_progress",
            title="海投已暂停等待接管",
            message=scrubber.mask_text(reason),
            level="warning",
            payload=serialize_campaign(campaign),
            pii_scrubber=scrubber,
        )

    async def _execute_campaign(self, campaign_id: str, container: Any, *, selected_only: bool = False) -> None:
        try:
            async with get_session_factory()() as session:
                row = await session.get(ApplyCampaign, campaign_id)
                if row is not None and row.status == "running":
                    await self._run_boss(session, row, container, selected_only=selected_only)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Never dump raw prompts, URLs, browser output or provider credentials into the log.
            logger.warning("BOSS campaign %s paused (%s)", campaign_id, type(exc).__name__)
            reason = "模型或浏览器暂不可用，已暂停新增。请检查登录、预算及连接后再确认。"
            if isinstance(exc, BudgetExceededError):
                reason = "费用达到预算上限，已暂停新增。请检查账本后再确认。"
            async with get_session_factory()() as session:
                row = await session.get(ApplyCampaign, campaign_id)
                if row and row.status == "running":
                    await self.pause_campaign(session, campaign_id=campaign_id, container=container, reason=reason)
        finally:
            self._tasks.pop(campaign_id, None)
            container.boss_sync.watch.kick(container)

    async def _run_boss(
        self, session: AsyncSession, row: ApplyCampaign, container: Any, *, selected_only: bool = False,
    ) -> None:
        from app.channels.boss_pilot import BossPilot
        from app.services.boss_delivery import excluded_urls, job_identity, save_event
        from app.services.resume_service import opening_spec_for, scrubbed_resume_context

        cid, day, trial = row.id, row.last_run_day, row.dry_run
        ctrl = container.browser_control
        grant = row.grant_json
        strategy = CampaignStrategy.model_validate(normalize_strategy(json.loads(row.strategy_json)))
        task_id = self._task_id(cid, day, trial)
        scrubber = await _load_scrubber(session)
        resume = await session.get(Resume, row.resume_id) if row.resume_id else None
        if not resume or not resume.raw_text.strip():
            raise ValueError("missing resume")
        expected_name = None
        if not trial and getattr(strategy, "send_resume_on_match", False):
            expected_name = json.loads(grant).get("attachment_name")
            if not expected_name or expected_name != resume.file_name:
                raise ValueError("unverified attachment")
        context = scrubbed_resume_context(resume, scrubber)
        opening_spec = await opening_spec_for(session, resume, intern=set(strategy.recruitment_types) == {"intern"})
        known_urls = await excluded_urls(session, row)
        known = {job_identity(url) for url in known_urls}
        last_inbox = last_identity = float("-inf")
        sending = False
        blocked = ""
        filter_summary = ""
        platform_limit = False
        initial_count = row.applied_count
        initial_skips, initial_fails = row.skipped_count, row.failed_count
        bulk_skips = bulk_fails = 0
        selected = False
        checked_day = policy.today()

        def cancelled() -> bool:
            return self.is_cancelled(cid) or ctrl.is_stopped or ctrl.status == "handed_off"

        async def inbox(force: bool = False, *, finishing: bool = False) -> None:
            nonlocal last_inbox
            if trial or cancelled() or not row.account_key:
                return
            if container.boss_sync.watch.pending and not finishing:
                hint = await container.boss_sync.watch.consume(container, during_campaign=True)
                if hint and hint.get("status") == "awaiting_human":
                    raise RuntimeError("login required")
                if not force and hint:
                    return
            force = force or container.boss_sync.drafts_ready()
            next_full = getattr(container.boss_sync,"next_full",0)
            if next_full and time.monotonic()>=next_full:
                force=True
                container.boss_sync.next_full=0
            if not force and time.monotonic() - last_inbox < 60:
                return
            cfg = await load_all_settings(session)
            if not cfg.get("boss_auto_sync_enabled"):
                return
            interval = max(1, int(cfg.get("boss_scan_interval_minutes", 1))) * 60
            if not force and time.monotonic() - last_inbox < interval:
                return
            last_inbox = time.monotonic()
            # Do not share the browser with a concurrent scan or hold a write transaction.
            async with get_session_factory()() as scan_db:
                res = await container.boss_sync.run_sync(scan_db, container, source="campaign_end" if finishing else "campaign")
                if res.get("status") == "awaiting_human":
                    raise RuntimeError("login required")

        async def before_action() -> bool:
            nonlocal blocked, last_identity
            if cancelled() or blocked or platform_limit:
                return False
            await ctrl.wait_if_paused()
            if not trial and not sending:
                if not await journal.reconcile(session, row, container, scrubber):
                    blocked = "账号或验证状态异常，请本人核实。"
                    return False
                if await journal.streak(session, row.account_key) >= 20:
                    blocked = "连续 20 岗未确认发出，已暂停全局外发，请核对网络和回执。"
                    return False
                if not selected and not selected_only:
                    await inbox()
            if cancelled():
                return False
            await session.refresh(row)
            if row.status != "running" or row.dry_run != trial or row.grant_json != grant:
                return False
            if checked_day != day or day != policy.today():
                blocked = "上海日期已切换，本轮结束。"
                return False
            if not container.gateway.is_configured:
                blocked = "请检查 DeepSeek 配置。"
                return False
            await container.gateway.budget_guard.check_budget(session, task_id=task_id)
            if trial:
                return not cancelled()
            if row.authorization_status != "active" or not policy.grant_matches(row):
                blocked = "授权已失效，请重新核对。"
                return False
            # Read-only model/search loops use a short-lived identity. Every actual
            # contact step (open, greet) re-verifies in a dedicated browser space.
            if sending or time.monotonic() - last_identity >= 60:
                self.verified_key = await policy.account_identity(container)
                last_identity = time.monotonic()
            if not self.verified_key or self.verified_key != row.account_key:
                blocked = "BOSS 登录账号变更或无法验证，请重新确认。"
                return False
            await session.refresh(row)
            if sending:
                await container.gateway.budget_guard.check_budget(session, task_id=task_id)
                if expected_name and not selected:
                    await session.refresh(resume, attribute_names=["file_name"])
                    if resume.file_name != expected_name:
                        blocked = "附件已变化，请重新核对。"
                        return False
            return (not cancelled() and day == policy.today() and row.status == "running"
                    and row.authorization_status == "active" and row.grant_json == grant
                    and policy.grant_matches(row))

        async def progress(ev: MassApplyProgressEvent) -> None:
            nonlocal blocked, platform_limit, sending, last_inbox, filter_summary
            nonlocal initial_skips, initial_fails, bulk_skips, bulk_fails
            sending = ev.event_type == "applying"
            await session.refresh(row)
            lead, app, limited = await save_event(session, row, ev, scrubber, known)
            if not trial:
                journal.scope.set((session, lead, "") if sending and lead else None)
            platform_limit = platform_limit or limited
            if app:
                await container.notifier.emit(
                    event_type="application_created", title="BOSS 已核实发送", message=app.job_title,
                    level="success", payload=await serialize_application_with_template(session, app),
                    pii_scrubber=scrubber,
                )
            if lead is not None:
                await emit_campaign_queue_update(session, container, campaign_id=cid,
                                                 latest_lead=lead, pii_scrubber=scrubber)
            await session.refresh(row)
            if row.status != "running" or (cancelled() and ev.event_type != "awaiting_human"):
                return
            row.discovered_count = max(row.discovered_count, ev.discovered_count)
            if selected:
                if ev.apply_result:
                    initial_skips += ev.skipped_count
                    initial_fails += ev.failed_count
            else:
                bulk_skips, bulk_fails = ev.skipped_count, ev.failed_count
            row.skipped_count = initial_skips + bulk_skips
            row.failed_count = initial_fails + bulk_fails
            if app:
                row.applied_count += 1
                if (container.boss_sync.watch.enabled and row.applied_count == initial_count + 1
                        and not container.boss_sync.watch.target):
                    last_inbox = float("-inf")  # First verified recipient: bind at the next safe boundary.
            if ev.event_type == "awaiting_human" and ev.hitl:
                blocked = "需人工处理登录或验证。"
                await self._emit_hitl_pause(session, campaign=row, container=container, scrubber=scrubber,
                                            hitl_type=ev.hitl.reason, reason=ev.hitl.message, space_id=ev.hitl.space_id,
                                            company_name=ev.company_name or "BOSS", url=ev.hitl.url or ev.job_url)
                return
            if not trial and lead and await journal.streak(session, row.account_key) >= 20:
                blocked = "连续 20 岗未确认发出，已暂停全局外发，请核对网络和回执。"
            if ev.apply_result and ev.apply_result.evidence.get("verification_required"):
                blocked = "需人工处理登录或验证。"
            if (ev.event_type == "error" and not limited and not blocked
                    and not (lead and lead.delivery_stage in ("uncertain", "opened"))):
                blocked = (lead.skip_reason if lead else "") or scrubber.mask_text(ev.message) or "AI 或浏览器未完成，待人工核实。"
            if ev.event_type == "discovered":
                filter_summary = ""
                if receipt := ev.filter_receipt:
                    labels = [value for group in receipt.selected.values() for value in group]
                    values = " / ".join([receipt.city, receipt.query, *labels])
                    filter_summary = " · 网页已核对：" + scrubber.mask_text(values)
                    if receipt.detail_checks:
                        filter_summary += " · 逐岗核验：" + "、".join(receipt.detail_checks)
            summary = "试跑评估中" if trial else f"本轮有回执 {row.applied_count} 岗"
            row.summary_log = blocked or f"{summary}，已发现 {row.discovered_count} 岗{filter_summary}"
            await session.commit()
            await container.notifier.emit(event_type="campaign_progress", title="BOSS 试跑" if trial else "BOSS 托管",
                                          message=row.summary_log, level="info", payload=serialize_campaign(row),
                                          pii_scrubber=scrubber)

        async def recipient_locked(chat_id: str) -> bool:
            return await journal.locked(session, row.account_key, chat_id)

        async def priority_jobs() -> list[BossApplyResult]:
            """Yield the same browser between jobs to an independent one-job pilot."""
            nonlocal selected, platform_limit, blocked, last_identity
            results: list[BossApplyResult] = []
            while (not trial and not sending and not cancelled() and not blocked and not platform_limit
                   and await selection.waiting(session, row)):
                selected = True
                try:
                    last_identity = float("-inf")
                    if not await before_action():
                        break
                    quota = await policy.quota(session, row.account_key, strategy.daily_limit)
                    if not quota["remaining_today"]:
                        platform_limit = quota["platform_limited"]
                        break
                    job = await selection.claim(session, row)
                    if not job:
                        break
                    await emit_campaign_queue_update(session, container, campaign_id=cid,
                        latest_lead=await session.scalar(select(JobLead).where(JobLead.campaign_id == cid,
                            JobLead.approval_status == selection.REVIEWING, JobLead.job_url == job.job_url)),
                        pii_scrubber=scrubber)
                    # "Assessed" is not "sent". Do not let an old pending assessment
                    # suppress the new receipt. Prior contact/uncertainty still wins.
                    protected = await excluded_urls(session, row, include_assessed=False)
                    identity = job_identity(job.job_url)
                    if not any(job_identity(url) == identity for url in protected):
                        known.discard(identity)
                    await ctrl.update_activity(
                        action=f"单岗 Agent 正在核对 {job.company_name} · {job.job_title}",
                        site="BOSS 直聘", tier="L1", pii_scrubber=scrubber,
                    )
                    agent = BossPilot(
                        container.boss_adapter, strategy, json.dumps(context, ensure_ascii=False),
                        opening_spec=opening_spec, recipient_locked=recipient_locked,
                        db_session=session, task_id=task_id, before_action=before_action, dry_run=False,
                        applied_today=quota["today_boss_applied"] + quota["reserved_today"],
                        existing_job_urls=protected, space_id=None, on_progress=progress, is_cancelled=cancelled,
                    )
                    outcome = await agent.run_selected(job, preferences=await selection.preferences(session))
                    if not outcome:
                        blocked = blocked or "单岗任务中断，请核对授权及最新回执。"
                        break
                    results.extend(outcome)
                finally:
                    selected = False
            return results

        limits = await policy.quota(session, row.account_key, strategy.daily_limit)
        platform_limit = limits["platform_limited"]
        if trial or limits["remaining_today"] > 0:
            async with ctrl.session(action="只读评估 BOSS 岗位" if trial else "BOSS 智能投递",
                                    site="BOSS 直聘", tier="L1", campaign_id=cid, pii_scrubber=scrubber):
                if not selected_only and await before_action():
                    results = await container.boss_adapter.search_and_auto_apply(
                        strategy, json.dumps(context, ensure_ascii=False), resume_file_path=None, profile={},
                        opening_spec=opening_spec,
                        applied_today=0 if trial else limits["today_boss_applied"] + limits["reserved_today"],
                        existing_job_urls=known_urls, on_progress=progress, is_cancelled=cancelled,
                        db_session=session, task_id=task_id, before_action=before_action, dry_run=trial,
                        **({"priority_jobs": priority_jobs, "recipient_locked": recipient_locked} if not trial else {}),
                        **({"expected_resume_name": expected_name} if expected_name else {}),
                    )
                    # Defensive handling of platform refusal even if the adapter did not emit a per-job event.
                    if not trial and any(r.status == "skipped_daily_cap" for r in results or []):
                        if (await policy.quota(session, row.account_key, strategy.daily_limit))["remaining_today"]:
                            await session.merge(BossQuotaDay(account_key=row.account_key, day=day, limited=True))
                            await session.commit()
                            platform_limit = True
                if not trial:
                    await priority_jobs()
        await session.refresh(row)
        if row.status != "running" or row.grant_json != grant:
            return
        if cancelled() or blocked:
            if day == policy.today():
                await self.pause_campaign(session, campaign_id=cid, container=container, reason=blocked or "已暂停新增。")
                return
        if not trial and not selected_only:
            await inbox(force=initial_count != row.applied_count or platform_limit or bool(container.boss_sync.drafts), finishing=True)
        await session.refresh(row)
        if row.status != "running":
            return
        limits = await policy.quota(session, row.account_key, strategy.daily_limit)
        if not trial and (not limits["remaining_today"] or day != policy.today()):
            await selection.release(session, cid, "当日额度用完或已跨日，单岗任务已取消。")
        row.status = "completed"
        if trial:
            row.summary_log = f"只读试跑结束：发现 {row.discovered_count}，未开聊、未外发。"
        else:
            reason = ("平台今日已达限" if platform_limit else
                      "今日额度用完" if not limits["remaining_today"] else
                      "单岗任务已处理，请查看岗位回执" if selected_only else "本轮合适岗位已处理，稍后继续查找")
            row.summary_log = f"{reason}；今日有回执 {limits['today_boss_applied']} 岗。已授权会话独立跟进。"
            if limits["remaining_today"] and not platform_limit and not selected_only:
                row.next_retry_at = datetime.now(timezone.utc) + timedelta(minutes=30)
        await session.commit()
        await container.notifier.emit(event_type="campaign_progress", title="BOSS 本轮结束", message=row.summary_log,
                                      level="success", payload=serialize_campaign(row), pii_scrubber=scrubber)
