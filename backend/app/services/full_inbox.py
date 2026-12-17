"""Account inbox: discovery and history are read-only; writes need a second, explicit grant."""
from __future__ import annotations

import asyncio
import json
import re
from app.channels.boss_adapter import classify_boss_message_heuristic
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from app.db.models import (Application, BossConversation as Chat, InboxCursor, InboxTask,
                           InboxMessage, JobLead, Resume, CandidateProfile)
from app.db.init_db import load_all_settings
from app.llm.pii_scrubber import PIIScrubber
from app.services import boss_policy as policy, boss_receipts as journal
from app.services import boss_reply_service as reply
from app.services.boss_inbox_watch import WatchTarget, EXCLUDED_GOALS
from app.services.notifier import NotificationEvent


def approval(c):
    return json.loads(c.grant_json).get("approval_id", "")


async def cursor(db, c):
    if not c or not policy.grant_matches(c):
        return None
    state = await db.get(InboxCursor, c.account_key, populate_existing=True)
    if state and state.approval and state.approval == approval(c):
        return state


def live(state):
    return bool(state and state.mode == "auto" and state.day == policy.today())


async def status(db):
    c = await policy.current_grant(db)
    state = await cursor(db, c)
    if not state:
        return {"sync_scope": "campaign"}
    rows = (await db.scalars(select(InboxTask).where(InboxTask.account == state.account))).all()
    counts = Counter(t.stage for t in rows)
    resume = await db.get(Resume, c.resume_id)
    return dict(sync_scope="all", inbox_authorized=live(state), backfill_days=7,
                indexed=len(rows), reached_end=state.reached_end,
                scanned=sum(t.epoch == state.epoch for t in rows),
                history_loaded=sum(t.synced > 0 for t in rows),
                history_partial=sum(t.synced > 0 and not t.complete for t in rows),
                backlog=counts["read"]+counts["retry"]+counts["archive"],
                unanswered=counts["pending"], inbox_counts=counts,
                last_success=state.last_ok, deep_minutes=state.deep_minutes,
                fallback_seconds=state.fallback_seconds, attachment_name=resume.file_name if resume else "",
                approval_revision=policy.campaign_state(c,json.loads(c.strategy_json))["confirmation_token"])


def stamp(value):
    try:
        if str(value).isdigit():
            n = int(value)
            return n / 1000 if n > 1e11 else n if n > 1e9 else 0
        dt = datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt.replace(tzinfo=dt.tzinfo or policy.SHANGHAI_TZ).timestamp()
    except (ValueError, TypeError, AttributeError, OverflowError):
        return 0


def display_time(value):
    # Preserve structured dates, never arbitrary browser text or phone numbers.
    try:
        if not isinstance(value,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[.]\d{1,6})?(?:Z|[+-]\d{2}:\d{2})",value):
            return ""
        return datetime.fromisoformat(value.replace("Z","+00:00")).isoformat()
    except ValueError:
        return ""


def recover_times(messages,task):
    # Older snapshots may have treated ISO dates as contact details. Only the
    # last message has an independent timestamp, and only after thread sync.
    for msg in messages:
        if isinstance(msg,dict) and "隐藏" in str(msg.get("time","")):
            msg["time"]=""
            if (msg is messages[-1] and task.stamp and task.synced and task.stage not in ("read","retry")
                    and task.stamp <= task.synced+30 and msg.get("ordinal") is None):
                msg["time"]=datetime.fromtimestamp(task.stamp,policy.SHANGHAI_TZ).isoformat()


def recent(ts, now):
    return now-7*86400 <= ts <= now+30


def message_keys(messages):
    """A missing platform ID is scoped to the preceding anchor and occurrence."""
    anchor, counts = "", Counter()
    for m in messages:
        if m.mid:
            anchor = "id:" + m.mid
            counts.clear()
            yield anchor
        else:
            identity = (anchor,m.sender,m.time,m.msg_type,m.text)
            counts[identity] += 1
            yield json.dumps([*identity,counts[identity]],ensure_ascii=False)


def classify_job(c, row, task, evidence=""):
    s = json.loads(c.strategy_json)
    title = row.job_title or ""
    missing = []
    if not task.city:
        missing.append("工作城市")
    elif s.get("target_cities") and not any(x in task.city for x in s["target_cities"]):
        return "工作城市不符合偏好", ""
    if re.search(r"只招(?:全职|正式)|不招实习|校招正式(?:hc|岗|offer)|仅限正式", row.last_message_preview or "",re.I):
        return "明确要求正式岗，请本人核实", ""
    if "实习" not in title + evidence and re.search("秋招|春招|校园招聘|校招|应届生正式",title):
        return "非实习招聘批次", ""
    if "实习" not in title + evidence:
        if re.search("全职|社招|正式岗", title):
            return "非实习岗位", ""
        missing.append("是否招实习生")
    salary = re.search(r"(\d+)(?:[-~至]\d+)?元/[天日]",task.salary)
    if not salary:
        missing.append("实习日薪范围")
    elif int(salary[1]) < int(s.get("salary_min_daily") or 0):
        return "实习日薪低于设定底薪", ""
    if re.search(r"销售|电话客服|行政助理|主播|房产经纪|市场推广|人事专员|纯标注",title):
        return "岗位方向不符", ""
    tokens = re.findall(r"[a-zA-Z]{2,}|后端|可观测|性能|检索|搜索|安全|数据基础设施|大模型|智能体",
                        " ".join(s.get("target_roles",[])).lower())
    if "agent" in tokens or "llm" in tokens:
        tokens.extend(["智能体","大模型"])
    if not any(x in title.lower() for x in tokens):
        missing.append("具体工作内容")
    return "", "方便介绍一下" + "、".join(missing) + "吗？" if missing else ""


@dataclass
class InboxJob:
    """Verified live job metadata, never inserted into leads or applications."""
    account_key: str
    external_chat_id: str
    company_name: str
    job_title: str
    city: str
    salary_range: str
    job_url: str
    jd_text: str
    id: None = None
    custom_greeting: str = ""
    evidence_json: str = "{}"
    delivery_stage: str = ""
    attachment_note: str = ""


async def binding(db,c,row):
    state = await cursor(db,c)
    if not live(state) or row.account_key != c.account_key or not row.external_chat_id:
        return None
    t = await db.get(InboxTask,row.id,populate_existing=True)
    if not t or t.account != state.account or not re.fullmatch(r"[\w~-]+",t.job):
        return None
    url = f"https://www.zhipin.com/job_detail/{t.job}.html"
    if row.application_id:
        app = await db.get(Application,row.application_id,populate_existing=True)
        if not app or app.account_key != row.account_key or app.external_chat_id != row.external_chat_id:
            return None
        lead = await db.get(JobLead,app.job_lead_id) if app.job_lead_id else None
        if not lead or lead.account_key != c.account_key or reply.verified_boss_job_id(lead.job_url)!=t.job:
            return None
        if reply.resume_delivery_state(lead) == "uncertain":
            return None
        jd = lead.jd_text
    else:
        jd = "聊天页已核实的岗位卡片：" + " ".join([row.company_name,row.job_title,t.city,t.salary])
    resume = await db.get(Resume,c.resume_id,populate_existing=True)
    if not resume:
        return None
    job = InboxJob(c.account_key,row.external_chat_id,row.company_name,row.job_title,t.city,t.salary,url,jd)
    if row.application_id:
        job.evidence_json=lead.evidence_json
        job.delivery_stage=lead.delivery_stage
    return reply.ReplyContext(c,None,job,resume)


async def index(db,state,scan,scrubber,now):
    account = state.account
    rows = {r.external_chat_id:r for r in (await db.scalars(select(Chat).where(Chat.account_key==account))).all()}
    tasks = {t.cid:t for t in (await db.scalars(select(InboxTask).where(InboxTask.account==account))).all()}
    links = {}
    sent = set((await db.scalars(select(JobLead.id).where(JobLead.account_key==account,
                         JobLead.delivery_stage=="resume_sent"))).all())
    for app in (await db.scalars(select(Application).where(Application.account_key==account,
                                    Application.channel=="boss", Application.external_chat_id!=""))).all():
        k = app.external_chat_id
        links[k] = app if k not in links else None
    changed=0
    for item in scan.conversations:
        k = item.external_chat_id
        row = rows.get(k)
        app = links.get(k)
        if not row:
            row = Chat(account_key=account,external_chat_id=k,company_name=item.company_name,
                       hr_name=reply._clean(item.hr_name,scrubber),job_title=item.job_title,
                       autopilot_enabled=False, last_message_preview=reply._clean(item.last_message_preview,scrubber),
                       last_message_sender=item.last_message_sender,status_enum=item.status_enum)
            db.add(row)
            await db.flush()
            rows[k]=row
        if app and not row.application_id:
            row.application_id=app.id
        if app and app.job_lead_id:
            # Reuse verified delivery state; never infer attachment success from the sidebar.
            row.resume_sent=bool(row.resume_sent or app.job_lead_id in sent)
        t=tasks.get(row.id)
        if not t:
            t=InboxTask(cid=row.id,account=account,unread=0)
            db.add(t)
            tasks[row.id]=t
        if row.application_id:
            t.source="auto"
        t.epoch=state.epoch
        if scan.positions.get(k) or not t.position:
            t.position=scan.positions.get(k,0)
        if t.sidebar != item.last_msg_hash:
            t.sidebar=item.last_msg_hash
            t.unread=max(t.unread,item.unread_count)
            t.stamp=stamp(item.last_message_time) or t.stamp or 0
            t.stage="read"
            if row.goal_status not in EXCLUDED_GOALS and row.next_action!="verify_delivery":
                row.last_message_preview=reply._clean(item.last_message_preview,scrubber)
                row.last_message_sender=item.last_message_sender
                row.status_enum=item.status_enum
            t.due=now+(5 if t.synced and item.last_message_sender=="hr" else 0)
            changed+=1
    return changed


def skip_response(t,row):
    if row.last_message_sender!="hr" or row.goal_status in EXCLUDED_GOALS:
        return False
    text=row.last_message_preview
    rejected=classify_boss_message_heuristic(text,last_sender="hr")=="rejected"
    notice=bool(re.search(r"^(?:好的[，, ]*)?(?:收到(?:了)?|已收到|谢谢|感谢回复|明白了)[，。!！~ ]*$"
                r"|已收到.{0,8}简历|综合评估.{0,10}履历|简历推至|请您?耐心等待|附件简历已发送给"
                r"|简历.{0,5}(?:推给|转交|转给|投到).{0,28}(?:会联系|再联系|有进展|有推进)",text)
                and not re.search(r"[?？]|请.{0,4}(提供|补充|发来)|约面试|微信|接收面试",text))
    if notice and not rejected:
        # A final acknowledgment must not swallow an earlier unanswered question.
        for prev in reversed(json.loads(row.thread_messages_json or "[]")[:-1]):
            if prev.get("sender")=="me" or (prev.get("sender")=="system" and
                    reply._SENT_SYSTEM_CARD.fullmatch(re.sub(r"\s+","",prev.get("text","")))):
                break
            if prev.get("sender")=="hr" and re.search(r"[?？]|简历|面试|微信|请问|方便|到岗",prev.get("text","")):
                return False
    if not (rejected or notice) or reply.handoff_signal(text):
        return False
    if rejected:
        row.status_enum="rejected"
        row.goal_status="closed_rejected"
        row.autopilot_enabled=False
    t.detail="对方已拒绝" if rejected else "状态通知，无需回复"
    row.needs_attention=False
    row.next_action="await_hr"
    t.handled=t.latest
    t.stage="idle"
    return True


async def archive(db,row,t,snap,scrubber,now):
    messages=snap.messages
    keys=list(message_keys(messages))
    known={m.key:m for m in (await db.scalars(select(InboxMessage).where(InboxMessage.cid==row.id))).all()}
    start=next((known[k].ordinal-i for i,k in enumerate(keys) if k in known),
               max((m.ordinal for m in known.values()),default=-1)+1)
    thread=[]
    for i,(key,m) in enumerate(zip(keys,messages)):
        data=reply._clean(dict(sender=m.sender,text=m.text or ("[请求简历]" if m.msg_type=="resume_request" else ""),
                               time=m.time,msg_type=m.msg_type,status=m.status,card_buttons=m.card_buttons),scrubber)
        data["time"]=display_time(m.time)
        thread.append(data)
        msg=known.get(key)
        if not msg:
            msg=InboxMessage(cid=row.id,key=key,ordinal=start+i)
            db.add(msg)
            known[key]=msg
        msg.body=json.dumps(data,ensure_ascii=False)
    row.thread_messages_json=json.dumps(thread[-30:],ensure_ascii=False)
    row.turn_count=len(known)
    row.conversation_summary="；".join(("我" if m["sender"]=="me" else "HR")+"："+m["text"][:64]
                                  for m in (thread[:-16][-4:] or thread[-2:]) if m["sender"]!="system")
    row.company_name=snap.company_name or row.company_name
    row.hr_name=reply._clean(snap.hr_name or row.hr_name,scrubber)
    row.job_title=snap.job_title or row.job_title
    row.resume_sent=bool(row.resume_sent or snap.resume_already_sent or any(m.msg_type=="resume_sent" for m in messages))
    if t.job and t.job!=snap.external_job_id:
        t.detail="会话职位已变化，请核实"
        t.stage="human"
        return
    t.job,t.city,t.salary=snap.external_job_id,snap.city,snap.salary_range
    t.synced=now
    if t.stage in ("read","retry"): t.detail=""
    t.complete=snap.history_complete
    if t.source!="auto" and t.complete:
        first=next((m.sender for m in messages if m.sender in ("me","hr")),None)
        t.source={"me":"manual","hr":"incoming"}.get(first,"unknown")
    last=messages[-1]
    row.last_message_preview=thread[-1]["text"]
    row.last_message_sender=last.sender
    t.stamp=stamp(last.time)
    if t.latest != keys[-1]:
        t.due=now+5
        t.latest=keys[-1]
        t.detail=""
    row.last_msg_hash=snap.thread_hash
    if row.goal_status in EXCLUDED_GOALS or row.next_action=="verify_delivery":
        t.stage="held"
        return
    if last.sender=="system" and recent(t.stamp,now) and last.msg_type in ("interview_card","wechat_request","wechat_exchanged"):
        t.stage="human"
        t.detail="面试或联系方式卡片，请本人处理。"
        return
    if skip_response(t,row):
        return
    if last.sender!="hr" or not recent(t.stamp,now) or t.handled==t.latest or row.last_replied_msg_hash==snap.thread_hash:
        row.next_action="await_hr"
        row.needs_attention=False
        t.stage="idle"
        if last.sender=="me":
            t.handled=t.latest
            t.unread=0
        elif last.sender=="hr" and not t.stamp:
            t.detail="缺少可验证时间，仅同步"
        return
    row.needs_attention=True
    row.next_action="inspect"
    t.stage="pending"
    row.status_enum="asking_resume" if reply._live_file_request(snap,backfill=True) or snap.pending_resume_request else "follow_up"


async def run(manager,db,container,c,state,source,actions,hint,stats):
    def done(status,msg):
        return dict(status=status,message=msg,**stats)

    adapter=container.boss_adapter
    now=time.time()
    account=state.account
    ticket=(c.id,c.grant_json)
    async def valid():
        grant=await policy.current_grant(db)
        return (grant and ticket==(grant.id,grant.grant_json) and await cursor(db,grant)
                and (await load_all_settings(db)).get("boss_auto_sync_enabled") is True
                and container.browser_control.status not in ("paused","handed_off","stopping"))

    if manager.focus_until>time.monotonic():
        return done("no_change","正在查看原会话，稍后继续")
    if not await valid():
        return done("blocked","全量同步已关闭或授权已变化")
    scrubber=PIIScrubber.from_profile_rows((await db.scalars(select(CandidateProfile))).all())
    pin=getattr(adapter,"_last_chat_page",None)
    poll=state.fallback_seconds if manager.watch.status in ("blocked","fallback") else 60
    head=bool(hint or source=="manual" or not pin or pin.full_account!=account or now-manager.head_at>=poll)
    deep=now-state.deep>=state.deep_minutes*60
    if deep and not hint and state.reached_end and not state.offset_px:
        state.epoch+=1
        head=True
    if deep and not hint:
        state.deep=now
        for t in (await db.scalars(select(InboxTask).where(InboxTask.account==account,InboxTask.stage=="idle",
                                                       InboxTask.stamp>=now-604800))).all():
            if t.synced<now-state.deep_minutes*60:
                t.stage="read"
        await db.commit()
    scan_due=head or not state.reached_end or state.offset_px>0
    if scan_due:
        offset=0 if head else state.offset_px
        if not hint:
            active=await policy.authorized_campaign(db,container)
            if not active or ticket!=(active.id,active.grant_json):
                return done("blocked","账号或授权变化，未同步")
            await manager.watch.stop(container,"waiting")
        args=dict(full_account=account,offset_px=offset,chat_ids=None,max_conversations=150,db_session=db,task_id=c.id)
        if hint:
            args["watch_page"]=(hint.space,hint.page,hint.account)
            scan=await manager.watch.readback(container,hint,**args)
        else:
            scan=await adapter.scan_conversations(**args)
        if not scan or scan.status!="ok" or not await valid():
            return done("awaiting_human" if scan and scan.status=="awaiting_human" else "blocked",
                        "无法核实账号、聊天页或联系人列表，保留断点")
        if not hint:
            if offset==0:
                manager.head_at=now
            if offset==state.offset_px and (not state.reached_end or deep or offset):
                state.offset_px=scan.next_offset
                state.reached_end=state.reached_end or scan.reached_end
            if not scan.conversations and not scan.reached_end:
                return done("blocked","没有读取到有效联系人，覆盖范围待核实")
        stats["changed_count"]=await index(db,state,scan,scrubber,now)
        state.last_ok=time.time()
        await db.commit()  # preserve unread snapshot before opening any thread
        pin=adapter._last_chat_page
    if not pin or pin.full_account!=account:
        return done("blocked","聊天页已失效，等待重建")
    target=WatchTarget(c.id,c.grant_json,account,pin.space_id,pin.label,(("@inbox",state.approval),))
    if manager.watch.target!=target or hint or not manager.watch.reading():
        await manager.watch.bind(container,target)
    rows=(await db.execute(select(InboxTask,Chat).join(Chat,Chat.id==InboxTask.cid).where(
        Chat.account_key==account,InboxTask.account==account))).all()
    now=time.time()
    cfg=reply.get_boss_autopilot_config(await load_all_settings(db))
    can_send=bool(actions and live(state) and cfg["reply_mode"]!="draft_only"
                  and await journal.streak(db,account)<20)
    queued=[]
    for t,row in rows:
        if row.next_action=="verify_delivery" and not await journal.locked(db,account,row.external_chat_id):
            t.stage="held"
            await reply.require_human(db,container,row,"发送中断，未取得回执，请先到 BOSS 核实。")
        if t.stage=="pending" and not recent(t.stamp,now):
            t.stage="idle"
        if t.stage=="pending" and skip_response(t,row):
            continue
        if t.stage=="pending" and not row.application_id and not t.detail:
            mismatch,_=classify_job(c,row,t)
            if mismatch:
                t.stage="held"
                t.detail=mismatch
                await reply.require_human(db,container,row,mismatch)
                continue
        if t.stage=="pending" and not can_send:
            continue
        if t.epoch!=state.epoch and not state.reached_end and not t.position:
            continue
        if t.stage not in ("read","retry","pending","archive") or t.due>now:
            continue
        queued.append((t,row))
    queued.sort(key=lambda p:(p[0].due!=-1,p[0].stage=="archive",not p[0].unread,p[1].status_enum!="asking_resume",
                              p[0].stage!="pending",p[1].last_message_sender!="hr",-p[0].stamp,p[0].position))
    urgent=any(t.stage=="pending" and can_send for t,_ in rows)
    manager.next_full=time.monotonic()+(2 if queued or urgent or not state.reached_end else min(12,state.fallback_seconds))
    await db.commit()
    if hint and not stats["changed_count"] and not urgent:
        return done("no_change","会话预览无变化")
    for t,row in queued[:1 if source=="campaign" or hint or (scan_due and not state.reached_end) else 3]:
        if manager.watch.pending and not hint and not t.unread and t.stage!="pending":
            break
        if not await valid():
            return done("blocked","授权变化，停止处理")
        pin.positions[row.external_chat_id]=t.position
        page=(pin.space_id,pin.label,account)
        if t.stage=="pending":
            if not live(state) or row.goal_status in EXCLUDED_GOALS or row.next_action=="verify_delivery":
                t.stage="held"
                await db.commit()
                continue
            if await journal.locked(db,account,row.external_chat_id):
                t.stage="held"
                t.detail="回执不明，不重复发送"
                await db.commit()
                continue
            budget=await policy.authorized_campaign(db,container,check_budget=True,task_id=row.id)
            if not budget or not live(state):
                t.due=time.time()+60
                t.detail="等待预算或授权"
                await db.commit()
                continue
            row.autopilot_enabled=True
            await db.commit()
            turn=await reply.process_conversation_autopilot_turn(db,conv=row,container=container,
                    space_id=pin.space_id,watch_page=page,defer_model=True,full=True)
            if turn["status"]=="awaiting_human":
                return done("awaiting_human","需本人完成验证")
            t.detail=turn["block_reason"]
            if turn["executed_actions"]:
                stats["auto_replied_count"]+=1
                stats["resumes_sent_count"]+=int("send_resume" in turn["executed_actions"])
                t.handled=t.latest
                t.unread=0
                t.stage="read"
                t.due=time.time()+5
            elif row.next_action=="verify_delivery" or row.goal_status in EXCLUDED_GOALS:
                t.stage="held"
                if row.next_action=="verify_delivery":
                    await container.notifier.emit(event_type="boss.delivery_pending",title="发送待核实",
                        message=row.company_name+" · 正在复查，请勿重发",payload={"conversation_id":row.id})
            elif row.next_action=="await_hr":
                t.handled=t.latest
                t.stage="idle"
                t.unread=0
            elif turn["status"]=="blocked":
                t.stage="read"
                t.due=time.time()+10
            else:
                t.due=time.time()+(15 if "冷却" in t.detail else 3)
            await db.commit()
            continue
        snap=await adapter.fetch_conversation_thread(external_chat_id=row.external_chat_id,
              space_id=pin.space_id,page_label=pin.label,account_key=account,max_messages=t.depth,pii_scrubber=scrubber)
        if snap.status=="awaiting_human":
            return done("awaiting_human","请在 BOSS 完成登录或验证")
        if not await valid():
            return done("blocked","读取时授权已变化")
        await db.refresh(row)
        await db.refresh(t)
        if (snap.status!="ok" or snap.space_id!=pin.space_id or snap.external_chat_id!=row.external_chat_id
                or not snap.messages or not snap.thread_hash):
            t.stage="retry"
            t.detail="正文未覆盖，待重新定位 · "+(snap.status if not snap.error else
                next((x for x in ["列表定位未命中","会话身份未匹配","会话面板未就绪","无法核实目标","标签页","账号","会话或最新消息","身份或职位","超时","监听页"] if x in snap.error),"读取受阻"))
            t.due=time.time()+180
            await db.commit()
            continue
        previous=t.latest
        focused=t.due==-1
        await archive(db,row,t,snap,scrubber,time.time())
        if focused:
            manager.focus_until=time.monotonic()+30
            t.due=time.time()+30
            await container.notifier.emit(event_type="boss.thread_open",title="原会话已打开",
                message=row.company_name+" · 请在 Ego 聊天窗口查看，30 秒后继续同步",payload={"conversation_id":row.id})
        if previous!=t.latest:
            stats["changed_count"]+=1
            old=manager.drafts.pop(row.id,None)
            if old:
                old[1].cancel()
                await asyncio.gather(old[1],return_exceptions=True)
        if t.stage=="pending":
            signals=reply.detect_thread_signals(snap.messages,snapshot=snap,existing_resume_sent=row.resume_sent)
            reason=reply.handoff_signal(row.last_message_preview)
            if signals["hr_proposing_interview"] or signals["hr_asking_wechat"]:
                reason="面试邀请或联系方式请求，请本人处理"
            if re.search(r"谈薪|薪资期望|期望薪资|薪资要求|薪资面议|录用通知",row.last_message_preview):
                reason="涉及薪资或录用，请本人处理"
            if not row.application_id:
                mismatch,_=classify_job(c,row,t)
                reason=reason or mismatch
            if reason:
                t.stage="held"
                t.detail=reason
                await reply.require_human(db,container,row,reason)
                stats["needs_human_count"]+=1
            elif row.resume_sent and row.status_enum=="asking_resume":
                t.stage="idle"
                t.handled=t.latest
                t.detail="已有简历发送记录，不重复发送"
            elif not t.job:
                t.stage="human"
                t.detail="无稳定职位标识，不能自动外发"
        if t.stage=="human":
            await reply.require_human(db,container,row,t.detail)
        if not t.complete and len(snap.messages)>=t.depth and t.stage=="idle":
            t.depth+=40
            t.stage="archive"
        await db.commit()
        if focused:
            break
    await db.commit()
    if stats["changed_count"] or stats["auto_replied_count"]:
        await container.notifier.ws_hub.broadcast(NotificationEvent(event_type="boss.inbox_updated",
            title="BOSS 收件箱",message="会话已更新",payload=stats))
    return done("ok" if any(stats.values()) else "no_change",
                f"已索引 {len(rows)} 个会话，本次跟进 {stats['auto_replied_count']} 条")
