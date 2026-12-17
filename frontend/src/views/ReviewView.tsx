import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { create } from 'zustand'
import { ArrowUpRight, CheckCircle2, ChevronDown, Clock3, History, Inbox, RefreshCw, Send, X } from 'lucide-react'
import { api } from '@/api/client'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { Button, Skeleton } from '@/components/ui/primitives'
import { cn, formatTime } from '@/lib/utils'
import type { ReviewItem } from '@/types/api'

const sections = { pending: '待评估', unresolved: '待处理', records: '手选记录' }
type Section = keyof typeof sections
const useList = create<{ view: Section; focus: string; stamp: string; page: number; cid: string }>(
  () => ({view:'pending', focus:'', stamp:'', page:1, cid:''}))
export function showReview(view: Section, focus='') {
  useList.setState({view, focus, page:1})
  useWorkbenchStore.getState().setActiveTab('review')
  document.querySelector('main')?.scrollTo(0, 0)
}
function usePlan() {
  return useQuery({queryKey:['active-campaign'], queryFn:api.getActiveCampaign, refetchInterval:15000})
}
function label(job: ReviewItem) {
  if (job.state === 'success') return job.receipt === 'read' ? '已读' : job.receipt === 'delivered' ? '已送达' : '已发送'
  return job.state && {queued:'已排队', reviewing:'正在写招呼', sending:'发送中', uncertain:'待核实', failed:'未发送'}[job.state]
}
function useAck() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({job, read}: {job: ReviewItem; read:boolean}) => api.ackPick(job.id, job.version, read),
    onSuccess: () => client.invalidateQueries({queryKey:['review']}),
  })
}

export function PickNotices() {
  const cid = usePlan().data?.id ?? ''
  const {data} = useQuery({queryKey:['review',cid,'notices'], queryFn:()=>api.review(cid,'notices'),
    enabled:!!cid, refetchInterval:8000})
  const {mutate} = useAck()
  const [dismissed, setDismissed] = useState('')
  const job = data?.items[0]
  const key = job && job.id + ':' + job.version
  const success = job?.state === 'success'
  const visible = !!job && key !== dismissed
  function close(read=false) {
    if (!job) return
    setDismissed(key!)
    mutate({job,read}, {onError:()=>setDismissed('')})
    if (read) showReview('records', job.id)
  }
  useEffect(() => {
    if (!visible) return
    let timer: number | undefined
    function arm() {
      clearTimeout(timer)
      if (!document.hidden) timer = window.setTimeout(()=>close(), success ? 6000 : 10000)
    }
    arm()
    document.addEventListener('visibilitychange', arm)
    return ()=>{clearTimeout(timer);document.removeEventListener('visibilitychange',arm)}
  }, [visible, key])
  return <>
    <button aria-label={'手选记录，' + (data?.unread ?? 0) + ' 条未读'} title="手选记录"
      className="relative p-2 flex gap-1 items-center text-[13px] hover:text-accent" onClick={()=>showReview('records')}>
      <History size={17}/><span className="hidden xl:inline">手选记录</span>
      {!!data?.unread && <span className="rounded-full bg-accent text-white px-1.5 text-xs">{data.unread}</span>}
    </button>
    {visible && createPortal(<div role="status" style={{boxShadow:'var(--shadow-float)'}}
      className="fixed top-4 left-1/2 -translate-x-1/2 z-[70] w-[460px] max-w-[95vw] flex gap-3 items-center bg-surface px-4 py-3 rounded-xl border border-line text-ink">
      {success ? <CheckCircle2 size={23} className="shrink-0 text-[var(--status-ok)]"/> : <Clock3 size={23} className="shrink-0 text-[var(--status-warn)]"/>}
      <div className="flex-1 min-w-0 text-sm">
        <p className="font-semibold">{success ? '手选投递成功 · 招呼' + label(job) : '手选投递 · ' + label(job)}</p>
        <p className="break-words mt-1 text-ink-secondary">{job.company_name} · {job.job_title}</p>
        {!success && <p className="mt-1 text-xs text-ink-secondary">{job.reason || '请核对进度，勿重复发送。'}</p>}
      </div>
      <button className="text-link text-sm shrink-0" onClick={()=>close(true)}>{success ? '查看回执' : '查看进度'}</button>
      <button aria-label="关闭手选提醒" onClick={()=>close()}><X size={17}/></button>
    </div>,document.body)}
  </>
}

function Row({job, enabled, focused}: {job:ReviewItem;enabled:boolean;focused:boolean}) {
  const [open,setOpen] = useState(focused)
  const cid = job.campaign_id!
  const client = useQueryClient()
  const ack = useAck()
  const pick = useMutation({
    mutationKey:['request-job-agent',job.id], networkMode:'always', retry:false,
    mutationFn: async () => {
      try { return await api.requestJobAgent(job) }
      catch (e) {
        const result = await api.review(cid,'records',1,'',job.id)
          .catch(()=>{throw new Error('网络异常，暂时无法核实是否入队。请刷新查看手选记录，勿重复点击。')})
        if (!result.total) throw e
        return result.items[0]
      }
    },
    onSettled:()=>client.invalidateQueries({queryKey:['review',cid]}),
  })
  const status = label(job) || (pick.isPending ? '提交中' : pick.isSuccess ? '已排队' : '')
  const reason = job.reason || job.skip_reason || job.match_reason
  return <article className={cn('px-4 sm:px-6 py-4',open && 'bg-pane')}>
    <div className="flex items-center gap-3 sm:gap-6">
      <button aria-expanded={open} className="flex-1 text-left min-w-0"
        onClick={()=>{ if (!open && job.unread) ack.mutate({job,read:true});setOpen(!open) }}>
        <span className="flex gap-2 items-center">
          {job.unread && <span className="size-2 rounded-full bg-accent shrink-0" />}
          <strong className={cn('font-semibold text-[15px]', !open && 'truncate')}>{job.job_title}</strong>
          <span className="text-sm shrink-0 text-accent font-medium hidden sm:inline">{job.salary_range}</span>
          <ChevronDown size={15} className={cn('shrink-0 text-ink-muted',open && 'rotate-180')}/>
        </span>
        <span className="block text-sm text-ink-secondary mt-1 truncate">{[job.company_name,job.city].filter(Boolean).join(' · ')} <span className="sm:hidden">{job.salary_range}</span></span>
        <span className={cn('block text-[13px] mt-1.5 text-ink-muted', !open && 'truncate')}>
          {job.state ? (job.state === 'failed' || job.state === 'uncertain' ? reason : '手选于 ' + formatTime(job.requested_at)) : reason || '等待你选择'}
        </span>
      </button>
      <div className="shrink-0 text-right w-24">
        {status ? <span className={cn('text-sm font-semibold', job.state === 'success' ? 'text-[var(--status-ok)]' :
          job.state === 'failed' || job.state === 'uncertain' ? 'text-[var(--status-warn)]' : 'text-accent')}>{status}</span> :
          job.can_request_agent ? <Button variant="primary" disabled={!enabled} aria-label={'我要投：'+job.company_name+' · '+job.job_title}
          onClick={()=>{ if (!client.isMutating({mutationKey:['request-job-agent', job.id]})) pick.mutate() }}><Send size={14}/>我要投</Button> :
          <span className="text-sm text-ink-muted">需核实岗位</span>}
      </div>
    </div>
    {pick.error && !job.state && <p role="alert" className="text-sm text-[var(--status-err)]">{pick.error.message}</p>}
    {open && <div className="space-y-2 mt-4 pt-3 border-t border-line text-sm leading-6">
      {job.state && <p>手选 · {formatTime(job.requested_at)}　{label(job)} · {formatTime(job.changed_at)}</p>}
      {job.body && <p className="p-3 rounded-lg bg-accent-soft break-words">{job.body}</p>}
      {job.jd_snippet && <p className="text-ink-secondary whitespace-pre-wrap break-words">{job.jd_snippet}</p>}
      {job.match_reason && job.match_reason!==reason && <p>{job.match_reason}</p>}
      {job.job_url.startsWith('https://www.zhipin.com/') && <a className="text-link" target="_blank" rel="noreferrer" href={job.job_url}>查看岗位原文<ArrowUpRight size={14}/></a>}
    </div>}
  </article>
}

export function ReviewView() {
  const plan = usePlan()
  const campaign = plan.data
  const cid = campaign?.id ?? ''
  const {view,stamp,focus,page,cid:owner} = useList()
  const pending = view === 'pending'
  const snapshot = pending && owner === cid ? stamp : ''
  const client = useQueryClient()
  const {data,error,isLoading} = useQuery({
    queryKey:['review',cid,view,page,snapshot,focus],
    queryFn:()=>api.review(cid,view,page,snapshot,focus), enabled:!!cid, refetchInterval:4000,
    gcTime:0,
  })
  useEffect(()=>{
    if (cid && owner !== cid) useList.setState({cid,stamp:'',page:1})
    if (pending && !snapshot && data) {
      client.setQueryData(['review',cid,view,page,data.snapshot,focus],data)
      useList.setState({cid,stamp:data.snapshot})
    }
  },[cid,data,snapshot,owner,pending,view,page,focus,client])
  const enabled = !!(campaign?.authorized && campaign.authorization_status === 'active' && !campaign.dry_run &&
    ['running','completed'].includes(campaign.status))
  const pages = Math.max(1,Math.ceil((data?.total || 0)/25))
  const go = useWorkbenchStore(s=>s.setActiveTab)
  function change(n:number) {useList.setState({page:n});document.querySelector('main')?.scrollTo(0,0)}
  return <div className="mx-auto max-w-[1050px] px-4 sm:px-8 py-7 space-y-5">
    <div className="flex justify-between gap-2 items-start">
      <div><h1 className="text-2xl font-bold tracking-tight">待评估</h1>
        <p className="mt-2 text-sm leading-6 text-ink-secondary">你选岗位，AI 根据简历和岗位写招呼并发送。手选不受海投筛选条件限制，不主动发附件。</p>
      </div>
      {pending && <Button className="shrink-0" onClick={()=>{useList.setState({stamp:'',page:1});void client.invalidateQueries({queryKey:['review',cid]})}}>
        <RefreshCw size={15}/>{data?.new_count ? data.new_count+' 个新岗位' : '刷新'}</Button>}
    </div>
    <section className="panel overflow-hidden">
      <div className="flex gap-5 sm:gap-8 px-4 sm:px-6 border-b border-line">
        {(Object.keys(sections) as Section[]).map(k=><button key={k} aria-pressed={k===view} onClick={()=>showReview(k)}
          className={cn('py-4 border-b-2 font-medium text-sm',k===view?'text-accent border-current':'text-ink-secondary border-transparent')}>
          {sections[k]} {k===view && data ? ' · '+data.total : k==='records' && data?.unread ? ' · '+data.unread : ''}
        </button>)}
      </div>
      {pending && !enabled && campaign && <div className="bg-pane px-5 py-3 text-sm flex gap-3 flex-wrap text-ink-secondary">
        {campaign.status==='paused'?'新增投递已暂停。':'当前未授权正式投递。'}<button className="text-link" onClick={()=>go('boss_apply')}>核对投递方案<ArrowUpRight size={14}/></button></div>}
      {focus && <button className="text-link m-4" onClick={()=>showReview('records')}>查看全部手选记录</button>}
      {(plan.error || error) && <p role="alert" className="p-4 text-sm text-[var(--status-err)]">更新失败，正在重连。请勿重复提交。</p>}
      {isLoading || plan.isPending ? <Skeleton className="h-32"/> :
       !data?.items.length ? <div className="py-14 text-center text-sm text-ink-muted"><Inbox className="mx-auto mb-3" />{pending?'暂无待评估岗位':view==='records'?'暂无手选记录':'没有待处理的手选岗位'}</div> :
       <div className="divide-y divide-line">{data.items.map(job=><Row key={job.id+focus} job={job} enabled={enabled} focused={!!focus}/>)}</div>}
      {pages>1 && <div className="flex gap-3 px-5 py-3 text-sm items-center justify-end border-t border-line">
        <Button disabled={page<=1} onClick={()=>change(page-1)}>上一页</Button>{page} / {pages}
        <Button disabled={page>=pages} onClick={()=>change(page+1)}>下一页</Button>
      </div>}
    </section>
  </div>
}
