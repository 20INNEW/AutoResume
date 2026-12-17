"""Durable outbound journal. Recovery observes messages; it has no send capability."""
from __future__ import annotations

import json
import re
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.browser.contracts import BossApplyResult, BossJobItem, MassApplyProgressEvent
from app.channels.boss_discovery import verified_boss_job_id
from app.db.models import Application, BossConversation, BossDispatch, JobLead, utcnow
from app.services import boss_policy as policy

# Set for one browser owner only, including its authorization callbacks.
scope = ContextVar("boss_dispatch", default=None)
DELAYS = (15, 60, 180)


async def begin(payload, messages):
    owner = scope.get()
    if not owner:
        return None
    session, lead, conv_id = owner
    kind = "greeting" if payload["requireEmpty"] else payload["kind"]
    chat, job = payload["chatId"], payload["expectedJobId"]
    if not chat or not job or job != verified_boss_job_id(lead.job_url):
        raise ValueError("invalid conversation binding")
    if not payload.get("greeting") and await locked(session, lead.account_key, chat):
        raise ValueError("unresolved message")
    ids = [m.get("mid", "") for m in messages]
    attempt = BossDispatch(
        account=lead.account_key, lead_id=lead.id, day=policy.today(), conversation_id=conv_id,
        kind=kind, chat=chat, job=job, body=payload["expectedName"] if kind == "resume" else payload["replyText"],
        baseline=json.dumps(ids), due=utcnow()+timedelta(seconds=DELAYS[0]),
    )
    session.add(attempt)
    await session.commit()
    return attempt


async def locked(session, account, chat):
    if await session.scalar(select(JobLead.id).where(
        JobLead.channel == "boss", JobLead.account_key == account,
        JobLead.external_chat_id == chat, JobLead.delivery_stage.in_(("uncertain", "opened"))
    ).limit(1)):
        return True
    return bool(await session.scalar(select(BossDispatch.seq).where(
        BossDispatch.account == account, BossDispatch.chat == chat,
        BossDispatch.receipt == "", BossDispatch.kind != "cancelled").limit(1)))


async def streak(session, account):
    rows = await session.execute(select(BossDispatch.job, BossDispatch.receipt).where(
        BossDispatch.account == account, BossDispatch.day == policy.today(),
        BossDispatch.kind == "greeting").order_by(BossDispatch.seq.desc()))
    seen = set()
    for job, proof in rows:
        if proof:
            break
        seen.add(job)
    return len(seen)


async def finish(session, lead_id, kind, proof, *, cid=None):
    attempt = await session.scalar(select(BossDispatch).where(
        BossDispatch.lead_id == lead_id, BossDispatch.kind == kind,
        BossDispatch.conversation_id == cid if cid else BossDispatch.lead_id.is_not(None),
        BossDispatch.chat == proof.get("external_chat_id"), BossDispatch.job == proof.get("job_id"),
        BossDispatch.receipt == "").order_by(BossDispatch.seq.desc()))
    if attempt and proof.get("external_chat_id") == attempt.chat and proof.get("job_id") == attempt.job:
        attempt.receipt = json.dumps(proof, ensure_ascii=False)
        attempt.due = None


def observe(a, raw):
    if raw.get("jobId") != a.job or a.chat not in (raw.get("uid"), raw.get("encryptBossId")):
        return
    ids = json.loads(a.baseline)
    messages = raw.get("messages", [])
    if ids:
        anchor = [i for i,m in enumerate(messages) if ids[-1] and m.get("mid") == ids[-1]]
        if len(anchor) != 1:
            return
        messages = messages[anchor[0]+1:]
    matches = []
    for m in messages:
        mid = m.get("mid")
        if (not mid or mid in ids or re.match(r"^(temp|local|pending|draft)[_-]", mid, re.I)
                or m.get("failed") or m.get("pending")
                or m.get("recipient") and m["recipient"] != raw.get("uid")
                or m.get("recipientBossId") and m["recipientBossId"] != raw.get("encryptBossId")):
            continue
        if m.get("time"):
            try:
                at = datetime.fromisoformat(m["time"])
                if not at.tzinfo or not a.created_at.replace(tzinfo=timezone.utc)-timedelta(seconds=3) <= at <= utcnow()+timedelta(seconds=30):
                    continue
            except (TypeError, ValueError):
                continue
        elif not ids:
            continue
        status = m.get("status")
        if a.kind == "resume" and m.get("sender") == "system" and m.get("sentFile") in (
                a.body, re.sub(r"[.]pdf$", "", a.body, flags=re.I)) and m.get("time"):
            status = "sent"
        elif m.get("sender") != "me" or status not in ("read","sent","delivered"):
            continue
        elif a.kind == "resume":
            if m.get("msg_type") != "resume_sent" or m.get("filename") != a.body:
                continue
        elif m.get("msg_type") not in ("text","greeting") or m.get("text") != a.body:
            continue
        matches.append(dict(sender="me", status=status, job_id=a.job, message_id=mid, content_verified=True,
                            external_chat_id=a.chat, kind="resume" if a.kind=="resume" else "reply",
                            file_verified=a.kind=="resume"))
    return matches[0] if len(matches)==1 else None


async def reconcile(session, campaign, container, scrubber):
    """Called at safe browser boundaries only. Return False on a real gate."""
    from app.services.boss_delivery import save_event
    from app.services.campaign_service import emit_campaign_queue_update
    from app.services.full_inbox import cursor
    full = await cursor(session,campaign)
    stmt = select(BossDispatch, JobLead).outerjoin(JobLead, JobLead.id==BossDispatch.lead_id).where(
        BossDispatch.account==campaign.account_key, (JobLead.campaign_id==campaign.id) | (BossDispatch.lead_id.is_(None) & (BossDispatch.account == (full.account if full else ""))),
        BossDispatch.due <= utcnow(), BossDispatch.receipt=="").order_by(BossDispatch.due).limit(2)
    for a, lead in (await session.execute(stmt)).all():
        expected = (campaign.id, campaign.grant_json)
        current = await policy.authorized_campaign(session, container)
        if not current or (current.id, current.grant_json) != expected:
            a.due = utcnow()+timedelta(minutes=1)
            await session.commit()
            return False
        proof = None
        try:
            for i in range(2):
                if not lead:
                    from app.db.models import InboxTask
                    task = await session.get(InboxTask,a.conversation_id)
                    pin = getattr(container.boss_adapter, "_last_chat_page", None)
                    if not task or task.account!=a.account or task.job!=a.job or not pin or pin.full_account!=a.account:
                        break
                    pin.positions[a.chat]=task.position
                    res=await container.boss_adapter._read_chat(a.chat,pin.space_id,scrubber,job_id=a.job,
                        page_label=pin.label,account_key=a.account,receipt=True)
                else:
                    res = await container.boss_adapter._read_chat(a.chat, None, scrubber, job_id=a.job, receipt=True)
                if res.status == "awaiting_human":
                    a.due = utcnow()+timedelta(minutes=1)
                    await session.commit()
                    return False
                found = observe(a, res.data["thread"]) if res.success and res.status=="ok" else None
                if not found or i and found != proof:
                    proof = None
                    break
                proof = found
        except Exception:
            proof = None
        a.checks += 1
        a.due = (a.created_at + timedelta(seconds=DELAYS[a.checks]) if a.checks < len(DELAYS) else None)
        if proof and a.kind=="greeting" and lead.delivery_stage in ("uncertain","opened"):
            job = BossJobItem(company_name=lead.company_name, job_title=lead.job_title, job_url=lead.job_url,
                              hr_id=a.chat, external_job_id=a.job, custom_greeting=a.body)
            result = BossApplyResult(job_url=lead.job_url, status="applied", delivery_stage="greeted",
                external_chat_id=a.chat, greeting_sent=a.body, evidence={
                    "opened":{"external_chat_id":a.chat,"external_job_id":a.job},"greeted":proof},
                opening_audit=json.loads(lead.evidence_json).get("opening_audit",{}))
            ev = MassApplyProgressEvent(event_type="applied", job_url=lead.job_url, job_item=job,
                                        apply_result=result, message="已补核招呼回执")
            if not await session.scalar(select(Application.id).where(Application.job_lead_id==lead.id)):
                if campaign.last_run_day == a.day:
                    campaign.applied_count += 1
                    campaign.failed_count = max(0, campaign.failed_count - 1)
                await save_event(session, campaign, ev, scrubber, set(), sent_at=a.created_at)
        elif proof and a.kind != "greeting":
            await finish(session, a.lead_id, a.kind, proof, cid=a.conversation_id or None)
            if lead and a.kind == "resume":
                evidence = json.loads(lead.evidence_json)
                evidence.pop("resume_uncertain", None)
                evidence["resume_sent"] = proof
                lead.evidence_json = json.dumps(evidence, ensure_ascii=False)
                lead.delivery_stage, lead.attachment_note = "resume_sent", "已补核附件发送回执。"
            conv = await session.get(BossConversation, a.conversation_id) if a.conversation_id else None
            if conv and conv.external_chat_id == a.chat:
                if a.kind=="resume":
                    conv.resume_sent = True
                conv.auto_reply_count = (conv.auto_reply_count or 0)+1
                conv.last_auto_reply_at = a.created_at
                if conv.next_action=="verify_delivery":
                    conv.next_action, conv.needs_attention = "await_hr", False
        elif not a.due:
            if a.kind=="greeting":
                lead.skip_reason = "三次复查仍未确认，请在原会话核实，勿重发。"
                from app.db.models import Handpick
                task = await session.get(Handpick, lead.id)
                if task and task.state=="uncertain":
                    task.reason = lead.skip_reason
            elif a.conversation_id:
                conv = await session.get(BossConversation, a.conversation_id)
                if conv and conv.next_action=="verify_delivery":
                    from app.services.boss_reply_service import require_human
                    await require_human(session, container, conv, "复查仍未确认发出，请在原会话核实。")
        await session.commit()
        if not lead and (proof or not a.due):
            await container.notifier.emit(event_type="boss.delivery_rechecked",title="已确认送达" if proof else "待本人核实",
                message="会话回执已更新",payload={"conversation_id":a.conversation_id})
        if lead and (proof or not a.due):
            await emit_campaign_queue_update(session, container, campaign_id=campaign.id,
                                             latest_lead=lead, pii_scrubber=scrubber)
    return True
