"""Priority inbox for a user's explicit, single-position requests.

The lead is the queue entry. One campaign owns the browser; the queue never
creates a second writer, authorizes a campaign, or guesses whether a send worked.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select, update, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.contracts import BossJobItem
from app.channels.boss_discovery import verified_boss_job_id
from app.db.models import ApplyCampaign, CandidateProfile, JobLead, Handpick, utcnow
from app.services import boss_policy as policy
from app.services.boss_delivery import excluded_urls, job_identity

QUEUED = "agent_queued"
REVIEWING = "agent_reviewing"
STATES = {QUEUED: "queued", REVIEWING: "reviewing"}


def _no_contact_evidence(raw: str) -> bool:
    if raw in ("", "{}"):
        return True
    try:
        proof = json.loads(raw)
    except (TypeError, ValueError):
        return False
    if not isinstance(proof, dict) or set(proof) != {"opening_audit"}:
        return False
    audit = proof["opening_audit"]
    return (isinstance(audit, dict) and audit.get("delivery_stage") == "pending_review"
            and audit.get("receipt_verified") is False and audit.get("dry_run") is False)


def selectable(lead: JobLead, *, status: str = "discovered") -> bool:
    return bool(
        lead.channel == "boss" and not lead.dry_run and lead.account_key and lead.campaign_id
        and lead.delivery_stage == "pending_review" and lead.approval_status == status
        and not lead.external_chat_id and not lead.custom_greeting and _no_contact_evidence(lead.evidence_json)
        and lead.recommended_resume_id and lead.job_title and lead.company_name
        and verified_boss_job_id(lead.job_url)
    )


def _same_owner(lead: JobLead, row: ApplyCampaign) -> bool:
    return (lead.campaign_id == row.id and lead.account_key == row.account_key
            and lead.recommended_resume_id == row.resume_id)


def _live(row: ApplyCampaign):
    return select(ApplyCampaign.id).where(
        ApplyCampaign.id == row.id, ApplyCampaign.status.in_(("running", "completed")),
        ApplyCampaign.authorization_status == "active", ApplyCampaign.grant_json == row.grant_json,
        ApplyCampaign.last_run_day == policy.today(),
    ).exists()


def _same_version(lead: JobLead, stamp: str) -> bool:
    try:
        value = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    # SQLite stores UTC without tzinfo. A just-created event can still include it.
    def utc(t: datetime) -> datetime:
        return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t
    return bool(lead.updated_at and utc(lead.updated_at) == utc(value))


async def enqueue(
    session: AsyncSession, row: ApplyCampaign, lead_id: str, stamp: str,
) -> str:
    strategy = json.loads(row.strategy_json)
    if (row.status not in ("running", "completed") or row.authorization_status != "active"
            or row.last_run_day != policy.today() or not policy.grant_matches(row)
            or (row.authorized_day != policy.today() and not strategy.get("repeat_daily"))):
        raise HTTPException(409, "请先核对并恢复今天的投递方案。")
    lead = await session.get(JobLead, lead_id, populate_existing=True)
    if not lead or not _same_owner(lead, row):
        raise HTTPException(409, "岗位不属于当前账号、简历和方案。")
    if lead.approval_status in STATES:
        return STATES[lead.approval_status]
    if not selectable(lead) or not _same_version(lead, stamp):
        raise HTTPException(409, "岗位状态已变化，请查看最新回执。")
    remaining = (await policy.quota(session, row.account_key, strategy["daily_limit"]))["remaining_today"]
    waiting = list(await session.scalars(select(JobLead.job_url).where(
        JobLead.campaign_id == row.id, JobLead.approval_status.in_(tuple(STATES)),
    )))
    if remaining <= len(waiting):
        raise HTTPException(409, "今日没有可用的新增沟通额度。")
    protected = await excluded_urls(session, row, include_assessed=False)
    if any(job_identity(url) == job_identity(lead.job_url) for url in (*waiting, *protected)):
        raise HTTPException(409, "该岗位已排队、已联系或回执待核实，不重复发送。")
    changed = await session.execute(update(JobLead).where(
        JobLead.id == lead.id, JobLead.updated_at == lead.updated_at, JobLead.approval_status == "discovered",
        JobLead.delivery_stage == "pending_review", _live(row),
    ).values(approval_status=QUEUED, attempt_day=row.last_run_day))
    if not changed.rowcount:
        raise HTTPException(409, "授权或岗位已变化，请刷新后查看。")
    session.add(Handpick(lead_id=lead.id, campaign_id=row.id))
    await session.commit()
    return STATES[QUEUED]


def _pending(row: ApplyCampaign):
    return select(JobLead).where(
        JobLead.campaign_id == row.id, JobLead.approval_status == QUEUED,
        JobLead.attempt_day == row.last_run_day,
    ).order_by(JobLead.updated_at, JobLead.id).limit(1)


async def waiting(session: AsyncSession, row: ApplyCampaign) -> bool:
    return await session.scalar(_pending(row)) is not None


async def claim(session: AsyncSession, row: ApplyCampaign) -> BossJobItem | None:
    lead = await session.scalar(_pending(row).execution_options(populate_existing=True))
    if not lead:
        return None
    changed = await session.execute(update(JobLead).where(
        JobLead.id == lead.id, JobLead.approval_status == QUEUED, _live(row),
    ).values(approval_status=REVIEWING))
    if not changed.rowcount:
        return None
    await session.refresh(lead)
    if not _same_owner(lead, row) or not selectable(lead, status=REVIEWING):
        raise ValueError("selected job no longer eligible")
    job = BossJobItem(
        company_name=lead.company_name, job_title=lead.job_title, job_url=lead.job_url,
        external_job_id=verified_boss_job_id(lead.job_url), industry=lead.industry,
    )
    await transition(session, lead.id, 'reviewing')
    await session.commit()
    return job


async def release(session: AsyncSession, cid: str, reason: str) -> None:
    await session.execute(update(Handpick).where(
        Handpick.campaign_id == cid, Handpick.state.in_(("queued", "reviewing")),
    ).values(state="failed", reason=reason, version=Handpick.version + 1, changed_at=utcnow()))
    # Never release 'applying': it is a quota reservation until an actual receipt.
    await session.execute(update(JobLead).where(
        JobLead.campaign_id == cid, JobLead.approval_status.in_(tuple(STATES)),
    ).values(approval_status="failed", delivery_stage="failed", skip_reason=reason))


async def transition(session, lead_id, state, reason="", body=""):
    task = await session.get(Handpick, lead_id, populate_existing=True)
    if task and task.state not in ("success", "failed") and task.state != state:
        task.state, task.reason = state, reason
        task.version += 1
        task.changed_at = utcnow()
        if body:
            task.body = body
    return task


async def review_page(session, cid, view, page, size, snapshot="", focus=""):
    from app.services.campaign_service import serialize_queue_item
    # Freeze membership at first load. Later picks stay in their original slots.
    now = utcnow().replace(tzinfo=None)
    try:
        stamp = min(datetime.fromisoformat(snapshot), now) if snapshot else now
    except (TypeError, ValueError):
        raise HTTPException(400, "无效的列表时间。")
    base = select(JobLead, Handpick).outerjoin(Handpick, JobLead.id == Handpick.lead_id).where(
        JobLead.campaign_id == cid, JobLead.channel == "boss", JobLead.dry_run.is_(False))
    pending = (Handpick.lead_id.is_(None) & (JobLead.delivery_stage == "pending_review")
               & (JobLead.approval_status == "discovered"))
    terminal = Handpick.state.in_(("success", "failed", "uncertain"))
    unread = terminal & (Handpick.seen < Handpick.version)
    async def count(stmt):
        return await session.scalar(select(func.count()).select_from(stmt.subquery()))
    if view == "pending":
        stmt = base.where(JobLead.discovered_at <= stamp, or_(pending, Handpick.created_at > stamp))
        order = (JobLead.discovered_at.desc(), JobLead.id)
    else:
        stmt = base.where(Handpick.lead_id.is_not(None))
        order = (Handpick.created_at.desc(), JobLead.id)
        if view == "unresolved":
            stmt = stmt.where(Handpick.state != "success")
        if view == "notices":
            stmt = stmt.where(terminal, Handpick.notice < Handpick.version)
            order = (Handpick.changed_at, JobLead.id)
        if focus:
            stmt = stmt.where(JobLead.id == focus)
    items = []
    for lead, task in await session.execute(stmt.order_by(*order).offset((page-1)*size).limit(size)):
        item = serialize_queue_item(lead)
        item["jd_snippet"] = lead.jd_text or item["jd_snippet"]
        if task:
            proof = json.loads(lead.evidence_json or "{}").get("greeted", {})
            item.update(task_id=task.lead_id, version=task.version, state=task.state, reason=task.reason,
                        body=task.body, receipt=proof.get("status", "") if task.state == "success" else "",
                        requested_at=task.created_at.isoformat(), changed_at=task.changed_at.isoformat(),
                        unread=task.seen < task.version and task.state in ("success","failed","uncertain"))
        items.append(item)
    return dict(items=items, snapshot=stamp.isoformat(), total=await count(stmt),
                new_count=await count(base.where(pending, JobLead.discovered_at > stamp)),
                unread=await count(base.where(unread)))


async def preferences(session: AsyncSession) -> str:
    rows = await session.scalars(select(CandidateProfile).where(
        CandidateProfile.key.in_(("earliest_start_date", "reply_style_notes")),
        CandidateProfile.category == "preference", CandidateProfile.is_pii.is_(False),
    ))
    return "；".join(f"{r.label}：{r.value.strip()[:300]}" for r in rows if r.value.strip())
