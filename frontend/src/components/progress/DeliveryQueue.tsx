import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, Check, ChevronDown, ChevronRight, CircleHelp, ExternalLink, Inbox, MessageCircle, Search, Send } from 'lucide-react'
import { api } from '@/api/client'
import { Button, Input, Select, Skeleton } from '@/components/ui/primitives'
import { cn, formatRmb, formatTime } from '@/lib/utils'
import { showReview } from '@/views/ReviewView'
import { needsHandoff } from '@/lib/boss'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { BossConversation, CampaignQueueItem, DeliveryStage } from '@/types/api'

const stages: Record<DeliveryStage, [string, string]> = {
  pending_review: ['待评估', 'text-accent bg-accent-soft'],
  opened: ['已开聊', 'text-accent bg-accent-soft'],
  greeted: ['已发招呼', 'text-[var(--status-ok)] bg-emerald-500/10'],
  resume_sent: ['已发简历', 'text-[var(--status-ok)] bg-emerald-500/10'],
  skipped: ['已跳过', 'text-ink-secondary bg-muted'],
  uncertain: ['回执待核实', 'text-[var(--status-warn)] bg-amber-500/10'],
  failed: ['未完成', 'text-[var(--status-err)] bg-red-500/10'],
}

const agentHint = 'AI 只负责撰写和发送，不再筛选。结果保留在「手选记录」。'
const agentSteps = {
  queued: ['排队中', '已创建岗位任务，等待撰写'],
  reviewing: ['正在写招呼', 'AI 正在重读岗位要求并核对你的简历'],
  sending: ['发送中', '正在发送招呼并核实回执'],
}

function canChoose(job: CampaignQueueItem, campaignId?: string) {
  return !!(campaignId && job.campaign_id === campaignId && job.id && job.updated_at &&
    job.can_request_agent && job.delivery_stage === 'pending_review' && job.status === 'discovered' &&
    !job.agent_status && !job.dry_run && !job.external_chat_id)
}

function stageName(job: CampaignQueueItem, stage: DeliveryStage) {
  if (stage === 'pending_review' && job.dry_run) return job.match_reason ? '试跑 · 待核对' : '试跑 · 待评估'
  return (job.dry_run ? '试跑 · ' : '') + stages[stage][0]
}

function Receipts({ job, compact = false }: { job: CampaignQueueItem; compact?: boolean }) {
  // The queue verifies the job and its receipts. An old thread alone cannot prove delivery for this job.
  const stage = job.delivery_stage
  const resume = stage === 'resume_sent'
  const greeted = stage === 'greeted' || resume
  const opened = stage === 'opened' || greeted
  const steps = [['开聊', opened], ['招呼', greeted], ['简历', resume]] as const
  if (compact) return (
    <span className="hidden xl:flex items-start justify-between w-36">
      {steps.map(([label, confirmed], i) => {
        const ok = confirmed && !job.dry_run
        const hint = label + (job.dry_run ? '：试跑不外发' : ok ? '：已确认' : '：暂无凭证')
        return (
          <span key={label} title={hint} aria-label={hint}
            className={cn('relative flex flex-col items-center gap-1 text-xs', ok ? 'text-[var(--status-ok)]' : 'text-ink-muted')}>
            {i > 0 && <span className={cn('absolute top-2.5 right-[24px] w-9 border-t',
              ok && steps[i - 1][1] ? 'border-[var(--status-ok)]' : 'border-dashed border-line-strong')}/>}
            <span className={cn('w-5 h-5 rounded-full grid place-items-center',
              ok ? 'bg-emerald-500/10' : 'border border-line-strong')}>
              {ok ? <Check size={13} strokeWidth={2.75}/> : <span className="h-px w-1.5 bg-ink-muted"/>}
            </span>
            {label}
          </span>
        )
      })}
    </span>
  )
  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5">
      {steps.map(([label, ok]) =>
        <span key={label} className={cn('flex items-center gap-1', ok && !job.dry_run ? 'text-[var(--status-ok)]' : 'text-ink-muted')}>
          {ok && !job.dry_run ? <Check size={14}/> : <CircleHelp size={13}/>}
          {label} · {job.dry_run ? '试跑不外发' : ok ? '已确认' : '暂无凭证'}
        </span>)}
    </div>
  )
}

function DeliveryRow({ job, chat, canRequest, onRequest }: {
  job: CampaignQueueItem
  chat?: BossConversation
  canRequest: boolean
  onRequest: () => void
}) {
  const [open, setOpen] = useState(false)
  const go = useWorkbenchStore(s => s.setActiveTab)
  const select = useWorkbenchStore(s => s.setSelectedChatId)
  const client = useQueryClient()
  const mutationKey = ['request-job-agent', job.id]
  const request = useMutation({
    mutationKey,
    mutationFn: api.requestJobAgent,
    onSettled: () => Promise.all(['review', 'campaign-queue', 'active-campaign', 'boss-delivery-readiness']
      .map(key => client.invalidateQueries({ queryKey: [key] }))),
  })
  const current = request.variables?.updated_at === job.updated_at
  const stage = job.delivery_stage
  const step = job.status === 'applying' ? 'sending' :
    job.agent_status ?? (current && canRequest ? request.data?.agent_status : null)
  const progress = stage === 'pending_review' && !job.dry_run && step ? agentSteps[step] : null
  const showAction = canRequest && !progress
  const explanation = progress?.[1] || job.skip_reason || job.match_reason
  const cost = job.cost_rmb == null ? '—' : formatRmb(job.cost_rmb, 6).replace(/(\.\d\d\d*?)0+$/, '$1')
  const summary = <div className="col-span-full flex flex-1 gap-2 items-center text-[13px] min-w-0">
    <div className="flex-1 min-w-0">
      <p className="truncate text-ink-secondary" title={explanation}>{explanation || '暂无判断依据'}</p>
      {job.attachment_note && <p className={cn('mt-1 truncate', stage === 'resume_sent'
        ? 'text-[var(--status-ok)]' : 'text-[var(--status-warn)]')}>附件 · {job.attachment_note}</p>}
    </div>
    <span className="md:hidden text-ink-muted text-xs">{cost}</span>
  </div>
  return (
    <article className={cn('min-w-0', open && 'bg-surface-hover')}>
      <button onClick={() => setOpen(!open)} aria-expanded={open}
        className={cn('hover:bg-surface-hover grid w-full text-left gap-x-3 gap-y-2 grid-cols-[minmax(0,1fr)_auto] md:grid-cols-[minmax(0,1fr)_125px_76px_16px] xl:grid-cols-[minmax(0,1fr)_170px_110px_84px_16px] items-center px-4 sm:px-5 py-3.5',
          showAction && 'pb-2')}>
        <div className="min-w-0">
          <div className="flex gap-x-2 gap-y-0.5 flex-wrap items-baseline">
            <h3 className={cn('text-[15px] font-semibold', open ? 'break-all' : 'truncate')}>{job.job_title || '未标注岗位'}</h3>
            <span className="text-[13px] text-ink-secondary truncate">{job.company_name}</span>
          </div>
          <p className="text-xs mt-1.5 text-ink-muted truncate">
            {[job.city, job.salary_range, formatTime(job.updated_at)].filter(Boolean).join(' · ')}
          </p>
        </div>
        <Receipts job={job} compact/>
        <div className="justify-self-end md:justify-self-start">
          <span role="status" className={cn('inline-block rounded-md font-medium px-2 py-1 text-xs', stages[stage][1])}>
            {progress?.[0] ?? stageName(job, stage)}
          </span>
          <ChevronDown size={14} className={cn('md:hidden inline ml-1 text-ink-muted', open && 'rotate-180')}/>
          {chat && needsHandoff(chat) && <p className="mt-1 text-xs text-[var(--status-warn)]">待接管</p>}
        </div>
        <span className="hidden md:block font-mono text-[13px] text-right text-ink-secondary tabular-nums">{cost}</span>
        <ChevronDown size={15} className={cn('hidden md:block text-ink-muted transition-transform', open && 'rotate-180')}/>
        {!open && !showAction && summary}
      </button>
      {showAction && <div className="flex items-center gap-3 px-4 sm:px-5 pb-3.5">
        {open ? <p className="flex-1 text-[13px] text-ink-secondary">{agentHint}</p> : summary}
        <Button type="button" variant="primary" className="shrink-0" title={agentHint}
          loading={request.isPending} aria-label={`我要投：${job.company_name} · ${job.job_title}`}
          onClick={() => {
            if (client.isMutating({ mutationKey })) return
            onRequest()
            request.mutate({ id: job.id, campaign_id: job.campaign_id, updated_at: job.updated_at })
          }}>
          {!request.isPending && <Send size={14}/>}{request.isPending ? '提交中' : '我要投'}
        </Button>
      </div>}
      {request.error && stage === 'pending_review' && !progress &&
        <p role="alert" className="px-4 sm:px-5 pb-3 text-sm text-[var(--status-err)]">{request.error.message}</p>}
      {open && <div className="px-4 sm:px-5 pb-4 space-y-2.5 text-[13px] leading-relaxed break-words">
        <Receipts job={job}/>
        {job.attachment_note && <p><span className="text-ink-muted mr-2">附件回执</span>{job.attachment_note}</p>}
        {progress && <p className="text-accent">{progress[1]}</p>}
        <p><span className="text-ink-muted mr-2">{progress ? '上次评估' : '匹配依据'}</span>{job.match_reason || '暂无记录'}</p>
        {job.skip_reason && job.skip_reason !== job.match_reason && <p><span className="text-ink-muted mr-2">处理说明</span>{job.skip_reason}</p>}
        {job.jd_snippet && <p className="text-ink-secondary whitespace-pre-wrap"><span className="text-ink-muted mr-2">JD 摘要</span>{job.jd_snippet}</p>}
        {stage === 'uncertain' && <p className="text-[var(--status-warn)]">发送结果未确认，请先在 BOSS 核对，避免重复联系。</p>}
        <div className="flex gap-4 flex-wrap items-center">
          <span className="text-ink-secondary md:hidden">岗位费用 {cost}</span>
          {chat && <button className="text-link" onClick={() => { select(String(chat.id)); go('boss') }}>
            <MessageCircle size={14}/>查看与 {chat.hr_name} 的会话
          </button>}
          {/^(https?:)\/\//i.test(job.job_url) && <a className="text-link" target="_blank" rel="noreferrer" href={job.job_url}>岗位原文<ExternalLink size={13}/></a>}
        </div>
      </div>}
    </article>
  )
}

export function DeliveryQueue({ preview = false }: { preview?: boolean }) {
  const go = useWorkbenchStore(s => s.setActiveTab)
  const campaign = useQuery({ queryKey: ['active-campaign'], queryFn: api.getActiveCampaign, refetchInterval: 8_000 })
  const plan = campaign.data
  const id = plan?.id
  const authorized = !!(plan?.authorized && !plan.dry_run && plan.authorization_status === 'active' &&
    (plan.status === 'running' || plan.status === 'completed'))
  const queue = useQuery({
    queryKey: ['campaign-queue', id ?? 'latest'], queryFn: () => api.getCampaignQueue({ campaignId: id }),
    enabled: campaign.isSuccess,
    refetchInterval: q => q.state.data?.items.some(job => job.agent_status || job.status === 'applying')
      ? 2_000 : plan?.status === 'running' ? 5_000 : 20_000,
  })
  const conversations = useQuery({ queryKey: ['boss-conversations'], queryFn: () => api.listBossConversations() })
  const chats = new Map<string, BossConversation | undefined>()
  for (const c of conversations.data ?? []) {
    if (c.external_chat_id) chats.set(c.external_chat_id, chats.has(c.external_chat_id) ? undefined : c)
  }
  const [filter, setFilter] = useState('all')
  const [keyword, setKeyword] = useState('')
  const [limit, setLimit] = useState(30)
  // Keep the outcome visible if a requested job leaves the pending filter.
  const [requested, setRequested] = useState<Set<string>>(new Set())
  const jobs = (queue.data?.items ?? []).filter(job => job.channel === 'boss')
  const findChat = (job: CampaignQueueItem) => {
    if (job.dry_run || job.delivery_stage === 'skipped') return undefined
    const chat = chats.get(job.external_chat_id)
    if (chat?.company_name && job.company_name && chat.company_name !== job.company_name) return undefined
    if (chat?.job_title && job.job_title && chat.job_title !== job.job_title) return undefined
    return chat
  }
  const rows = jobs.filter(job => {
    const stage = job.delivery_stage
    return (filter === 'all' || (filter === 'trial' ? job.dry_run : stage === filter) ||
      (filter === 'pending_review' && requested.has(job.id))) &&
      [job.company_name, job.job_title, job.city, job.match_reason, job.skip_reason, job.attachment_note].join(' ').toLowerCase().includes(keyword.trim().toLowerCase())
  })
  const visible = rows.slice(0, preview ? 5 : limit)
  const error = campaign.error || queue.error
  return (
    <section className="panel overflow-hidden min-w-0">
      <div className="px-4 sm:px-5 py-4 flex flex-wrap items-center gap-3 justify-between">
        <h2 className="font-semibold text-base">{preview && id ? '本轮岗位' : '岗位回执'}
          {queue.data && <span className="ml-2 text-ink-muted text-sm font-normal tabular-nums">
            {queue.data.summary.total > jobs.length ? '最近 ' + jobs.length + ' / ' + queue.data.summary.total : jobs.length}
          </span>}
        </h2>
        {preview ? <button className="text-link" onClick={() => go('progress')}>全部进度<ArrowUpRight size={14}/></button> :
          <div className="flex items-center gap-2 max-w-full">
            <div className="relative min-w-0">
              <Search size={14} className="absolute top-2 left-2.5 text-ink-muted"/>
              <Input className="pl-8" value={keyword} onChange={e => setKeyword(e.target.value)} placeholder="搜索公司、岗位或理由"/>
            </div>
            <Select aria-label="按回执筛选" value={filter} onChange={e => {
              if (e.target.value === 'pending_review' && !plan?.dry_run) return showReview('pending')
              setFilter(e.target.value)
              setRequested(new Set())
            }} className="shrink-0">
              <option value="all">全部回执</option>
              <option value="trial">仅试跑</option>
              {Object.entries(stages).map(([key, [label]]) => <option key={key} value={key}>{label}</option>)}
            </Select>
          </div>}
      </div>
      {error ? <p role="alert" className="p-5 text-sm text-[var(--status-err)]">无法加载岗位：{error.message}</p> :
        queue.isPending ? <Skeleton className="h-28 mx-5 mb-5"/> :
        rows.length === 0 ? <div className="border-t border-line px-6 py-10 flex flex-col items-center gap-2 text-sm">
          <Inbox className="text-ink-muted mb-1" size={26} strokeWidth={1.5}/>
          <p>{jobs.length ? '没有符合条件的岗位' : '本轮还没有岗位记录'}</p>
          {!jobs.length && <p className="text-[13px] text-ink-muted text-center">开始后可逐岗查看匹配依据、开聊、招呼和简历回执。</p>}
          {jobs.length > 0 && <button className="text-link" onClick={() => {setKeyword(''); setFilter('all')}}>清除筛选</button>}
        </div> :
        <>
          {visible.some(job => canChoose(job, id)) &&
            <p className="px-4 sm:px-5 pb-3 text-[13px] leading-relaxed text-ink-secondary">
              <button className="text-link mr-3" onClick={() => showReview('pending')}>进入待评估专页<ArrowUpRight size={14}/></button>
              {authorized ? <>点「我要投」，{agentHint}</> :
                <>如需指定岗位，请先
                  <button className="text-link" onClick={() => go('boss_apply')}>
                    {plan?.authorization_status === 'paused' ? '核对方案并恢复投递' : '核对并授权正式投递'}
                    <ArrowUpRight size={14}/>
                  </button>
                </>}
            </p>}
          <div className="hidden md:grid grid-cols-[minmax(0,1fr)_125px_76px_16px] xl:grid-cols-[minmax(0,1fr)_170px_110px_84px_16px] gap-3 px-5 py-2.5 text-xs text-ink-muted bg-pane border-y border-line">
            <span>岗位 / 匹配依据</span><span className="hidden xl:block">沟通回执</span><span>最新进度</span><span className="text-right">AI 费用</span>
          </div>
          <div className="divide-y divide-line">
            {visible.map(job =>
              <DeliveryRow key={job.id} job={job} chat={findChat(job)}
                canRequest={authorized && canChoose(job, id)}
                onRequest={() => setRequested(prev => new Set(prev).add(job.id))}/>)}
          </div>
          {rows.length > (preview ? 5 : limit) &&
            <div className="border-t border-line p-3 text-center">
              <Button variant="ghost" onClick={() => preview ? go('progress') : setLimit(limit + 30)}>
                {preview ? '查看全部 ' + rows.length + ' 个岗位' : '加载更多'}<ChevronRight size={14}/>
              </Button>
            </div>}
        </>}
    </section>
  )
}
