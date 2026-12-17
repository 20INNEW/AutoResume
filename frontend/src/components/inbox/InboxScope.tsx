import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ShieldCheck, Inbox } from 'lucide-react'
import { api } from '@/api/client'
import { Button } from '@/components/ui/primitives'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { BossConversation, BossSyncStatus } from '@/types/api'
import { InboxDialog } from './InboxDialog'
import { BossChatLink } from './BossChatLink'

export const origins: Record<string,string> = {auto:'自动投递',manual:'本人发起',incoming:'HR 主动联系',unknown:'来源未确认'}

export function InboxScope({status:s, token, chats}:{status:BossSyncStatus;token:string;chats:BossConversation[]}) {
  const [dialog,setDialog]=useState<'preview'|'auto'|'stop'|null>(null)
  const [file,setFile]=useState(false)
  const client=useQueryClient()
  const notify=useWorkbenchStore(x=>x.pushToast)
  const full=s.sync_scope==='all'
  const enabled=full && s.auto_sync_enabled
  const canReply=enabled && s.inbox_authorized && s.reply_mode!=='draft_only'
  const pending=chats.filter(c=>c.inbox_stage==='pending')
  const change=useMutation({
    mutationFn: async () => dialog==='stop'
      ? api.updateBossSyncConfig({auto_sync_enabled:false,auto_send_resume:false,reply_mode:'draft_only'})
      : api.authorizeInbox(dialog==='auto'?'auto':'preview',token,dialog==='auto'&&file?s.attachment_name||'':''),
    onSuccess: next=>{
      client.setQueryData(['boss-sync-status'],next)
      client.invalidateQueries({queryKey:['boss-conversations']})
      notify({level:'success',title:dialog==='stop'?'已停止会话托管':dialog==='auto'?'已开启今日全量托管':'全量只读同步已开启'})
      setDialog(null)
    }
  })
  function open(mode:typeof dialog) {change.reset();setFile(false);setDialog(mode)}
  return <div className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface px-4 py-3">
    <div className="flex flex-wrap items-center gap-x-5 gap-y-1">
      <b className="inline-flex items-center gap-2"><Inbox size={17} className="text-accent"/>
        {!full?'仅当前投递计划':!enabled?'全量同步已暂停':canReply?'全量托管 · 今日有效':'全量只读同步'}</b>
      {full ? <div className="flex flex-wrap gap-x-4 gap-y-1 text-[13px] text-ink-secondary tabular-nums">
        <span title="只统计网页实际读取到的联系人">已索引 {s.indexed} · {s.reached_end?'已到列表底部':'本轮已扫描 '+s.scanned}</span>
        <span title={'正文未完整覆盖 '+s.history_partial+' 条'}>正文 {s.history_loaded} · 待补 {s.backlog}</span>
        <span className="font-medium text-accent">待回复 {s.unanswered}</span>
        <span>索要简历 {pending.filter(c=>c.status_enum==='asking_resume').length}</span>
        <span>待接管 {chats.filter(c=>c.goal_status==='needs_human'||c.status_enum==='interview_invite').length}</span>
      </div> : <span className="text-ink-secondary">可同步历史投递、本人发起和 HR 主动联系的会话。</span>}
    </div>
    <div className="flex gap-2">
      {enabled && <Button size="xs" onClick={()=>open('stop')}>停止会话托管</Button>}
      <Button size="xs" variant="primary" disabled={enabled&&!s.reached_end}
        onClick={()=>open(enabled?'auto':'preview')}><ShieldCheck size={15}/>
        {!enabled?'全量只读同步':!s.reached_end?'正在建立索引':canReply?'调整今日授权':'开启全量托管'}</Button>
    </div>
    {dialog && <InboxDialog title={dialog==='stop'?'停止会话托管？':dialog==='preview'?'同步整个 BOSS 收件箱？':'授权今日全量托管'} busy={change.isPending} onDismiss={()=>setDialog(null)}>
      <div className="space-y-4 leading-6">
        {dialog==='stop'? <p>关闭监听、自动回复和按需发简历。保留聊天记录，不停止海投。</p>:dialog==='preview'?
          <p>将读取当前账号所有可访问的招聘会话并保存脱敏记录。打开会话可能改变 BOSS 已读状态。同步期间停止自动跟进，不回复、不发附件。</p>:
          <>
            <p>包括历史投递、本人发起和 HR 主动联系的会话。AI 将核实并补回最近 7 天未答复的消息，继续处理新消息。授权至北京时间今天结束。</p>
            <p className="rounded-lg bg-canvas p-3">当前 {pending.length} 条候选，另有 {s.backlog} 条待补查。本人回复后等 HR 下一条消息再接回；面试、薪资和换微信交给你。</p>
            <label className="flex items-start gap-2"><input className="mt-1.5" type="checkbox" checked={file} disabled={!s.attachment_name} onChange={e=>setFile(e.target.checked)}/>
              岗位符合条件且 HR 明确索要时，发送 BOSS 当前同名附件：{s.attachment_name||'无可用附件'}</label>
          </>}
        {change.error && <p role="alert" className="text-[var(--status-warn)]">{change.error.message}</p>}
        <div className="flex justify-end gap-2"><Button onClick={()=>setDialog(null)} disabled={change.isPending}>取消</Button>
          <Button variant="primary" loading={change.isPending} onClick={()=>change.mutate()}>{dialog==='stop'?'确认停止':dialog==='auto'?'确认托管并补回':'开始只读同步'}</Button></div>
      </div>
    </InboxDialog>}
  </div>
}

export function ChatDetails({chat:c}:{chat:BossConversation}) {
  return <aside className="hidden w-[212px] shrink-0 space-y-5 overflow-auto border-l border-line px-5 py-5 min-[980px]:block">
    <div><p className="mb-2 text-xs text-ink-muted">会话来源 · {origins[c.source||'unknown']}</p>
      <h2 className="break-words font-semibold">{c.job_title||'岗位待核实'}</h2>
      <p className="mt-1 text-[13px] text-ink-secondary">{[c.city,c.salary].filter(Boolean).join(' · ')}</p></div>
    <div className="space-y-2 border-y border-line py-4 text-[13px]">
      {Object.entries({'简历':c.resume_sent?'已发送':'暂无回执','消息':c.turn_count+' 条','跟进费用':'¥'+(c.cost_rmb||0).toFixed(4),
        '最近核对':c.last_checked?new Date(c.last_checked*1000).toLocaleTimeString('zh-CN'):'等待同步',
        '历史正文':c.history_complete?'已到开头':'未完整覆盖'}).map(([k,v])=><div key={k} className="flex justify-between"><span className="text-ink-muted">{k}</span>{v}</div>)}
    </div>
    <p className="text-[13px] leading-5 text-ink-secondary">{c.handoff_reason||c.inbox_detail||(c.inbox_stage==='pending'?'HR 消息待答复':c.autopilot_enabled?'等待 HR 新消息':'仅同步，不自动外发')}</p>
    <BossChatLink/>
  </aside>
}
