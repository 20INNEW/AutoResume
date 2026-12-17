"""BOSS delivery receipts. Count proof of outbound messages, not clicks or approval."""
from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.contracts import MassApplyProgressEvent
from app.channels.boss_discovery import verified_boss_job_id
from app.db.models import Application, ApplyCampaign, BossQuotaDay, JobLead, Handpick
from app.llm.pii_scrubber import PIIScrubber
from app.services.progress_service import build_standard_progress_data


def job_identity(url: str) -> str:
    """BOSS attribution query strings rotate; compare stable job-detail paths."""
    parsed = urlsplit(url)
    return parsed.path.rstrip("/") if "/job_detail/" in parsed.path else url


async def excluded_urls(
    session: AsyncSession, campaign: ApplyCampaign, *, include_assessed: bool = True,
) -> set[str]:
    # Unbound legacy submissions never confer consent; err on the side of not resending.
    sent = await session.scalars(select(Application.portal_url).where(
        Application.channel == "boss", Application.account_key.in_((campaign.account_key, "")),
    ))
    if campaign.dry_run:
        # Each explicitly requested preview may have different, unsaved-before-last-run preferences.
        return {url for url in sent if url}
    protected = (JobLead.delivery_stage.in_(("opened", "uncertain", "greeted", "resume_sent"))
                 | JobLead.approval_status.in_(("applying", "applied")) | (JobLead.external_chat_id != ""))
    if include_assessed:
        protected |= JobLead.id.in_(select(Handpick.lead_id).where(Handpick.campaign_id == campaign.id))
        protected |= ((JobLead.campaign_id == campaign.id) & (JobLead.attempt_day == campaign.last_run_day)
                      & JobLead.delivery_stage.in_(("skipped", "pending_review")))
    assessed = await session.scalars(select(JobLead.job_url).where(
        JobLead.channel == "boss", JobLead.account_key.in_((campaign.account_key, "")),
        JobLead.dry_run == campaign.dry_run, protected,
    ))
    return {url for url in (*sent, *assessed) if url}


def _sent(proof: dict[str, Any], chat_id: str, job_id: str, kind: str) -> bool:
    return bool(
        chat_id and job_id and proof.get("external_chat_id") == chat_id and proof.get("job_id") == job_id
        and proof.get("kind") == kind and proof.get("sender") == "me"
        and (kind != "resume" or proof.get("file_verified") is True)
        and proof.get("content_verified") is True and proof.get("status") in ("sent", "delivered", "read")
        and isinstance(proof.get("message_id"), str) and proof["message_id"].strip()
    )


def _opening_audit(data: dict[str, Any], scrubber: PIIScrubber) -> dict[str, Any]:
    """Persist only known copy fields; never trust a draft to attest to a send."""
    text_fields = (
        "version", "introduction", "experience", "match_sentence", "closing",
        "issue", "correction_reason", "jd_quote", "resume_quote",
    )
    audit = {field: scrubber.mask_text(data[field]) for field in text_fields if isinstance(data.get(field), str)}
    if type(data.get("length")) is int and data["length"] >= 0:
        audit["length"] = data["length"]
    if type(data.get("valid")) is bool:
        audit["valid"] = data["valid"]
    if type(data.get("rewrites")) is int and data["rewrites"] in (0, 1):
        audit["rewrites"] = data["rewrites"]
    cost = data.get("decision_cost_rmb")
    if type(cost) in (int, float) and 0 <= cost < math.inf:
        audit["decision_cost_rmb"] = round(cost, 8)
    return audit


async def save_event(
    session: AsyncSession, campaign: ApplyCampaign, ev: MassApplyProgressEvent, scrubber: PIIScrubber,
    known: set[str], *, sent_at: datetime | None = None,
) -> tuple[JobLead | None, Application | None, bool]:
    """Commit the receipt before reporting counters. Stops cannot roll back a successful send."""
    result = ev.apply_result
    limited = bool(result and result.status == "skipped_daily_cap")
    if limited and not campaign.dry_run:
        await session.merge(BossQuotaDay(account_key=campaign.account_key, day=campaign.last_run_day, limited=True))
    if not ev.job_url:
        if limited:
            await session.commit()
        return None, None, limited

    job = ev.job_item
    lead = await session.scalar(select(JobLead).where(
        JobLead.campaign_id == campaign.id, JobLead.job_url == ev.job_url,
        JobLead.account_key == campaign.account_key, JobLead.dry_run == campaign.dry_run,
    ).order_by(JobLead.updated_at.desc()).limit(1))
    if lead and lead.delivery_stage in ("greeted", "resume_sent"):
        if limited:
            await session.commit()
        return lead, None, limited

    if lead is None:
        lead = JobLead(
            channel="boss", campaign_id=campaign.id, account_key=campaign.account_key,
            dry_run=campaign.dry_run, recommended_resume_id=campaign.resume_id,
            company_name=scrubber.mask_text(ev.company_name or (job.company_name if job else "")),
            company_domain="www.zhipin.com", company_size=ev.company_size,
            job_title=scrubber.mask_text(ev.job_title or (job.job_title if job else "")),
            city=ev.city, salary_range=ev.salary_range, job_url=ev.job_url,
            industry=job.industry if job else "",
        )
        session.add(lead)
    task = await session.get(Handpick, lead.id, populate_existing=True) if lead.id else None
    if task and task.state in ("failed", "success"):
        return lead, None, limited
    if not sent_at:
        lead.attempt_day = campaign.last_run_day
    if job and job.jd_text:
        lead.jd_text = scrubber.mask_text(job.jd_text)
    lead.match_score = float(ev.jd_match_score or (job.match_score if job else 0) or lead.match_score or 0)
    lead.match_reason = scrubber.mask_text(ev.match_reason or (result.match_reason if result else "") or lead.match_reason or "")
    lead.skip_reason = scrubber.mask_text(ev.skip_reason or (result.skip_reason if result else "") or "")
    lead.cost_rmb = (lead.cost_rmb or 0) + max(float(ev.cost_rmb or 0), float(result.cost_rmb or 0) if result else 0)
    lead.attachment_note = scrubber.mask_text(
        getattr(ev, "attachment_note", "") or getattr(result, "attachment_note", "") or ""
    )
    lead.external_chat_id = (result.external_chat_id if result else ev.external_chat_id) or lead.external_chat_id or ""
    stage = ev.delivery_stage or (result.delivery_stage if result else None)
    evidence = result.evidence if result else ev.evidence
    proof: dict[str, Any] = {}
    if evidence and not campaign.dry_run:
        # Keep exact opaque receipt IDs for inbox binding, not arbitrary browser data.
        fields = {"external_chat_id", "external_job_id", "job_id", "sender", "kind", "file_verified",
                  "content_verified", "message_id", "status", "at"}
        proof = {
            step: {k: v for k, v in entry.items() if k in fields and isinstance(v, (str, int))}
            for step, entry in evidence.items() if step in ("opened", "greeted", "resume_sent") and isinstance(entry, dict)
        }
    opened, greeting = proof.get("opened", {}), proof.get("greeted", {})
    receipt = bool(
        stage in ("greeted", "resume_sent") and ev.event_type == "applied" and job and result
        and ev.job_url == job.job_url == result.job_url
        and job.external_job_id and job.external_job_id == verified_boss_job_id(job.job_url)
        and job.hr_id == result.external_chat_id == opened.get("external_chat_id")
        and opened.get("external_job_id") == job.external_job_id
        and result.greeting_sent and result.greeting_sent == job.custom_greeting
        and result.status == "applied" and _sent(greeting, job.hr_id, job.external_job_id, "reply")
    )
    if receipt:
        attachment = proof.get("resume_sent", {})
        if (stage == "resume_sent" and result.delivery_stage == "resume_sent"
                and json.loads(campaign.strategy_json).get("send_resume_on_match") is True
                and _sent(attachment, job.hr_id, job.external_job_id, "resume")
                and not evidence.get("resume_uncertain")
                and attachment["message_id"] != greeting["message_id"]):
            lead.attachment_note = "已核实发出指定附件。"
        elif stage == "resume_sent" or attachment or evidence.get("resume_uncertain") is True:
            stage = "greeted"
            proof["resume_uncertain"] = True
            lead.attachment_note = "已招呼，附件发送结果不明，请在 BOSS 手动核对，禁止补发。"
        elif not task and not lead.attachment_note and json.loads(campaign.strategy_json).get("send_resume_on_match"):
            lead.attachment_note = "已招呼，未核实附件发送，请待对方允许或手动确认。"
    if campaign.dry_run:
        stage = "skipped" if ev.event_type == "skipped" else "pending_review"
        receipt = False
    elif limited or ev.event_type in ("skipped", "already_applied"):
        if stage not in ("uncertain", "opened"):
            stage = "skipped"
        receipt = False
    elif ev.event_type == "applying":
        stage = "pending_review"
    elif ev.event_type == "applied" and not receipt:
        stage = "uncertain"
        lead.skip_reason = "缺少发出凭证，请在 BOSS 手动核实。"
    elif not stage:
        stage = "failed" if ev.event_type == "error" else "pending_review"
    if not receipt and stage in ("greeted", "resume_sent"):
        stage = "uncertain"
    # Only after the stage and receipt are final. Keep drafts out of custom_greeting.
    if result and result.opening_audit:
        proof["opening_audit"] = {
            **_opening_audit(result.opening_audit, scrubber),
            "dry_run": campaign.dry_run,
            "delivery_stage": stage,
            "receipt_verified": receipt,
            "total_cost_rmb": round(lead.cost_rmb, 8),
        }
    if task and ev.event_type != "applying" and stage in ("pending_review", "skipped", "failed"):
        stage = "failed"
        lead.skip_reason = lead.skip_reason or scrubber.mask_text(ev.message) or "未发送，请核对岗位"
        if "opening_audit" in proof:
            proof["opening_audit"]["delivery_stage"] = stage
    lead.evidence_json = json.dumps(proof, ensure_ascii=False)
    lead.delivery_stage = stage
    lead.approval_status = (
        "applied" if receipt else "skipped" if stage == "skipped"
        else "applying" if ev.event_type == "applying" and not campaign.dry_run
        else "failed" if stage in ("uncertain", "failed") else "discovered"
    )
    row = None
    if receipt and job_identity(ev.job_url) not in known:
        await session.flush()
        label = "BOSS 招呼及附件已发送" if stage == "resume_sent" else "BOSS 招呼已发送"
        lead.custom_greeting = scrubber.mask_text(result.greeting_sent)
        row = Application(
            job_lead_id=lead.id, channel="boss", account_key=campaign.account_key,
            external_chat_id=lead.external_chat_id, company_name=lead.company_name,
            company_domain=lead.company_domain, industry=lead.industry, job_title=lead.job_title,
            city=lead.city, salary_range=lead.salary_range, portal_url=lead.job_url,
            resume_id=campaign.resume_id, stage_normalized="applied", stage_raw_label=label,
            progress_data_json=json.dumps(build_standard_progress_data(
                stage_normalized="applied", stage_raw_label=label, note=lead.custom_greeting or label,
            ), ensure_ascii=False),
        )
        if sent_at:
            row.applied_at = sent_at
        session.add(row)
        known.add(job_identity(ev.job_url))
    if receipt:
        from app.services.boss_receipts import finish
        await finish(session, lead.id, "greeting", greeting)
        if stage == "resume_sent":
            await finish(session, lead.id, "resume", attachment)
    if task:
        from app.services.boss_selection import transition
        state = ("success" if receipt else "sending" if ev.event_type == "applying"
                 else "uncertain" if stage in ("opened", "uncertain") else "failed")
        reason = lead.skip_reason
        if state == "uncertain":
            from app.db.models import BossDispatch
            due = await session.scalar(select(BossDispatch.due).where(BossDispatch.lead_id == lead.id,
                BossDispatch.kind == "greeting", BossDispatch.receipt == ""))
            if due:
                reason = "正在自动复查，请勿重复投递。" if "失败" not in reason else "平台提示发送失败，正在核实原消息，请勿重发。"
        await transition(session, lead.id, state, reason,
                         scrubber.mask_text(job.custom_greeting) if job and job.custom_greeting else "")
    await session.commit()
    return lead, row, limited
