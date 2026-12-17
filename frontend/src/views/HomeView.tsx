import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, ArrowRight, FileUp, FileCheck2, Pause, RefreshCw, SearchCheck, ShieldCheck, Square, Wallet } from 'lucide-react'
import { api } from '@/api/client'
import { ConversationPriority } from '@/components/progress/ConversationPriority'
import { DeliveryQueue } from '@/components/progress/DeliveryQueue'
import { Button, Skeleton, StatusDot } from '@/components/ui/primitives'
import { canFollow, dailyBudgetFull, resumeRequestsOnly } from '@/lib/boss'
import { cn, formatRmb } from '@/lib/utils'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { ApplyCampaign, BossDeliveryReadiness, HealthStatus } from '@/types/api'

function Quota({ ready, health, plan }: { ready?: BossDeliveryReadiness; health?: HealthStatus; plan?: ApplyCampaign | null }) {
  const go = useWorkbenchStore(s => s.setActiveTab)
  const client = useQueryClient()
  const check = useMutation({
    mutationFn: () => api.getBossDeliveryReadiness(true),
    onSuccess: status => client.setQueryData(['boss-delivery-readiness'], status),
  })
  const quota = ready?.account_verified || ready?.platform_limited ? ready : undefined
  const cap = quota && Math.min(quota.platform_daily_cap, plan?.authorized ? plan.strategy.daily_limit : quota.platform_daily_cap)
  const ratio = quota && cap ? Math.min(1, quota.remaining_today / cap) : 0
  return (
    <div className="grid grid-cols-2 border-t border-line lg:border-t-0 lg:border-l">
      <div className="p-4 sm:px-6 grid content-center">
        <span className="text-[13px] text-ink-secondary">今日剩余额度</span>
        <p className="flex items-baseline gap-2 my-1">
          <strong className={cn('text-[28px] leading-10 tabular-nums tracking-tight', quota?.remaining_today === 0 && 'text-[var(--status-warn)]')}>
            {quota?.remaining_today ?? '—'}
          </strong>
          {quota && <span className="text-sm text-ink-muted">/ {cap}</span>}
        </p>
        <div aria-hidden="true" className="h-1.5 rounded-full bg-muted overflow-hidden mb-2">
          <div className="bg-accent h-full rounded-full" style={{ width: (ratio * 100) + '%' }}/>
        </div>
        {!quota && ready?.ego_browser_available
          ? <button onClick={() => check.mutate()} disabled={check.isPending} title="使用 Ego Lite 读取当前 BOSS 登录账号，不发送消息"
              className="text-link justify-self-start">{check.isPending ? '核验中…' : '核验 BOSS 账号'}</button>
          : <p className="text-xs text-ink-muted">
              {!quota ? '浏览器状态待确认' : quota.platform_limited ? 'BOSS 今日已限额' :
                '已投 ' + quota.today_boss_applied + (quota.reserved_today ? ' · 预留 ' + quota.reserved_today : ' · 北京时间')}
            </p>}
        {!quota && (check.isSuccess || check.isError) &&
          <p role="status" className="text-xs text-[var(--status-warn)]">{check.error?.message || '未核验，请检查登录状态。'}</p>}
      </div>
      <button onClick={() => go('analytics')} className="p-4 sm:px-6 border-l border-line grid content-center text-left hover:bg-surface-hover">
        <span className="flex gap-2 items-center text-[13px] text-ink-secondary"><Wallet size={15}/>今日 AI 费用</span>
        <strong className="text-[22px] sm:text-2xl leading-10 my-1 tabular-nums tracking-tight break-all">{health ? formatRmb(health.today_cost_rmb, 5) : '—'}</strong>
        <span className="text-xs text-ink-muted">{health ? '日预算 ' + formatRmb(health.daily_budget_rmb) : '暂不可用'}</span>
        {health && health.reserved_rmb > 0 && <span className="text-xs text-ink-muted mt-1">调用预留 {formatRmb(health.reserved_rmb, 5)}</span>}
        <span className="text-xs text-accent mt-1 inline-flex items-center gap-1">费用明细<ArrowRight size={12}/></span>
      </button>
    </div>
  )
}

function CurrentTask({ campaign, ready, hasResume }: {
  campaign: ApplyCampaign | null; ready?: BossDeliveryReadiness; hasResume: boolean
}) {
  const client = useQueryClient()
  const go = useWorkbenchStore(s => s.setActiveTab)
  const toast = useWorkbenchStore(s => s.pushToast)
  const sync = useQuery({ queryKey: ['boss-sync-status'], queryFn: api.getBossSyncStatus })
  const following = canFollow(campaign, sync.isSuccess ? sync.data : undefined)
  const requestOnly = resumeRequestsOnly(campaign, sync.isSuccess ? sync.data : undefined)
  const running = campaign?.status === 'running'
  const paused = campaign?.authorization_status === 'paused' || campaign?.status === 'paused'
  const active = running || !!campaign?.authorized
  const trial = !!campaign?.dry_run
  const exhausted = !!(ready?.platform_limited || (ready?.account_verified && !ready.remaining_today))
  const control = useMutation({
    mutationFn: async ({ id, action }: { id: string; action: 'pause' | 'stop' }) =>
      action === 'pause' ? api.pauseCampaign(id) : api.stopCampaign(id),
    onSuccess: (result, vars) => {
      if (result.campaign?.id === vars.id && client.getQueryData<ApplyCampaign>(['active-campaign'])?.id === vars.id) {
        client.setQueryData(['active-campaign'], result.campaign)
      }
      // The server broadcasts the pause/stop and its scope, including to this tab.
      if (useWorkbenchStore.getState().wsStatus !== 'connected') {
        toast({ level: 'info', title: vars.action === 'pause' ? '已暂停新增投递' : '已停止本轮自动化' })
      }
    },
    onSettled: async () => {
      await Promise.all(['active-campaign', 'chat-history', 'boss-sync-status', 'campaign-queue', 'boss-conversations', 'boss-delivery-readiness']
        .map(key => client.invalidateQueries({ queryKey: [key] })))
    },
  })
  const latest = campaign?.summary_log.trim().split('\n').at(-1)
  const scope = campaign ? [campaign.strategy.target_roles.join('、'), campaign.strategy.target_cities.join('、')].filter(Boolean).join(' · ') : ''
  const title = !hasResume && !active ? '先从简历开始' :
    campaign?.authorization_status === 'stopped' ? '本轮自动化已停止' :
    trial && running ? '只读试跑中 · 不外发' :
    trial && campaign?.status === 'completed' ? '试跑结束 · 未外发' :
    campaign?.status === 'failed' ? '任务未完成' :
    exhausted && !trial ? '今日新增额度已用完' :
    paused ? '已暂停新增投递' :
    running && campaign?.authorized ? (following ? '边投边聊' : '正在投递') :
    campaign?.status === 'completed' ? '本轮搜索结束' :
    campaign?.authorized ? '方案已授权' : hasResume ? '核对投递偏好' : '等待简历'
  const subtitle = !hasResume && !active ? '上传简历，查看推荐方向。确认偏好后，可先只读试跑。' :
    !active && campaign?.status === 'draft' && campaign.missing_fields.length ?
      '待确认：' + campaign.missing_fields.join('、') :
    paused || campaign?.authorization_status === 'stopped' ? latest || scope :
    exhausted && !trial ? '今天不再新增联系。' + (following || requestOnly ? '已授权会话继续按权限跟进。' : '已有消息可在会话页处理。') :
    active || campaign?.status === 'failed' || campaign?.status === 'completed' ?
      latest || scope || '请在岗位列表查看最新回执。' :
    scope || '让 DeepSeek 逐岗阅读 JD，由你决定何时开始联系。'
  return (
    <div className="px-4 py-5 sm:px-6 min-w-0">
      <div className="flex gap-2 items-center flex-wrap">
        <Activity size={19} className="text-accent"/>
        <h2 className="font-semibold text-lg">{title}</h2>
        {campaign?.authorized && !trial && <button onClick={() => go('boss')} className="text-xs px-2 py-1 bg-accent-soft rounded-md text-accent">
          {following ? '普通消息自动跟进' : requestOnly ? '按需发简历 · 仅授权当日' : '已授权 · 查看跟进设置'}
        </button>}
        {campaign && active && !trial && <span className="text-[13px] text-ink-muted tabular-nums">
          本轮已投 {campaign.applied_count} · 跳过 {campaign.skipped_count}
        </span>}
      </div>
      <p title={subtitle} className="my-2 text-sm leading-relaxed text-ink-secondary line-clamp-2 break-words">{subtitle}</p>
      <div className="flex flex-wrap items-center gap-2 mt-3">
        {active && campaign ? <>
          {campaign.authorized && !trial && !paused && <Button loading={control.isPending && control.variables.action === 'pause'}
            disabled={control.isPending} onClick={() => control.mutate({ id: campaign.id, action: 'pause' })}
            title="仅暂停新增，已授权的消息跟进继续">
            <Pause size={13}/>{following ? '暂停新增，只跟进' : '暂停新增'}
          </Button>}
          <Button variant="danger" disabled={control.isPending}
            loading={control.isPending && control.variables.action === 'stop'}
            onClick={() => control.mutate({ id: campaign.id, action: 'stop' })}><Square size={12}/>{trial ? '停止试跑' : '停止并撤销授权'}</Button>
          <button className="text-link px-1" onClick={() => go('boss_apply')}>{paused && !exhausted ? '核对后恢复' : '查看方案'}<ArrowRight size={14}/></button>
        </> : !hasResume ?
          <Button variant="primary" onClick={() => go('resume')}><FileUp size={15}/>上传简历</Button> :
          <Button variant="primary" onClick={() => go('boss_apply')}>{trial ? '核对正式方案' : '设置投递方案'}<ArrowRight size={14}/></Button>}
        {!active && hasResume && <Button variant="ghost" onClick={() => go('resume')}>查看简历推荐</Button>}
        {exhausted && campaign?.authorized && <button className="text-link" onClick={() => go('boss')}>跟进已有会话</button>}
      </div>
      {control.error && <p role="alert" className="text-sm text-[var(--status-err)] mt-2">{control.error.message}</p>}
    </div>
  )
}

function GettingStarted() {
  const go = useWorkbenchStore(s => s.setActiveTab)
  return (
    <section className="panel p-5">
      <h2 className="font-semibold">从简历到开聊</h2>
      <ol className="divide-y divide-line mt-2">
        {([
          [FileCheck2, '哪些岗位适合我？', '从简历中提取经验，查看推荐方向与理由。', 'resume'],
          [SearchCheck, '想去哪儿、找什么工作？', '确认城市、招聘类型、日薪、HR 活跃度和数量，再试跑。', 'boss_apply'],
          [ShieldCheck, '哪些消息交给 AI？', '普通问答和 HR 索要简历可分别授权。换微信、约面由你处理。', 'boss_apply'],
        ] as const).map(([Icon, title, body, tab]) => <li key={title}>
          <button onClick={() => go(tab)} className="flex items-center text-left gap-4 py-4 w-full group">
            <Icon size={21} className="text-accent shrink-0"/>
            <span className="flex-1"><strong className="text-sm font-medium">{title}</strong>
              <span className="block mt-1 text-[13px] text-ink-muted">{body}</span>
            </span>
            <ArrowRight size={16} className="text-ink-muted group-hover:text-accent"/>
          </button>
        </li>)}
      </ol>
    </section>
  )
}

export function HomeView() {
  const client = useQueryClient()
  const settings = useWorkbenchStore(s => s.setSettingsOpen)
  const ws = useWorkbenchStore(s => s.wsStatus)
  const health = useQuery({ queryKey: ['health'], queryFn: api.getHealth, refetchInterval: 15_000 })
  const resumes = useQuery({ queryKey: ['resumes'], queryFn: api.listResumes })
  const ready = useQuery({ queryKey: ['boss-delivery-readiness'], queryFn: () => api.getBossDeliveryReadiness(false), refetchInterval: 15_000 })
  const plan = useQuery({ queryKey: ['active-campaign'], queryFn: api.getActiveCampaign, refetchInterval: 8_000 })
  const refresh = useMutation({ mutationFn: () => client.refetchQueries({ type: 'active' }) })
  const error = health.error || plan.error || ready.error || resumes.error
  const online = !error && ws === 'connected'
  const hasResume = !!resumes.data?.length
  return (
    <div className="max-w-[1376px] mx-auto px-3.5 sm:px-6 lg:px-8 py-5 sm:py-6 space-y-4 lg:space-y-5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <h1 className="text-xl sm:text-[24px] font-semibold tracking-tight">求职工作台</h1>
          <span className="text-xs sm:text-[13px] font-semibold text-[var(--status-ok)]">BOSS 直聘</span>
        </div>
        <div className="flex gap-2 items-center text-xs text-ink-muted">
          <StatusDot tone={online ? 'ok' : 'warn'}/>{error ? '数据异常' : online ? '事件已连接' : '事件重连中'}
          <button aria-label="刷新工作台" title="刷新工作台" className="p-2 hover:bg-muted rounded-md" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
            <RefreshCw size={15} className={cn(refresh.isPending && 'animate-spin')}/>
          </button>
        </div>
      </div>
      {error && <p role="alert" className="text-sm text-[var(--status-err)]">部分数据无法更新，请检查本地服务并刷新：{error.message}</p>}
      {health.isSuccess && dailyBudgetFull(health.data) && <p role="alert" className="text-sm text-[var(--status-warn)]">
        今日 AI 费用与预留额度已达预算，新的模型调用将暂停。<button className="underline" onClick={() => settings(true)}>查看预算</button>
      </p>}
      {!error && health.data && (!health.data.deepseek_configured || !ready.data?.ego_browser_available) &&
        <div className="flex items-center gap-3 flex-wrap text-[13px] text-[var(--status-warn)]">
          {!health.data.deepseek_configured && <button onClick={() => settings(true)} className="underline">配置 DeepSeek</button>}
          {ready.data && !ready.data.ego_browser_available && <span>浏览器未就绪。{ready.data.ego_detail || '请检查 Ego Lite。'}</span>}
        </div>}
      <section className="panel overflow-hidden grid lg:grid-cols-[1fr_440px] xl:grid-cols-[1fr_500px]">
        {plan.isPending || resumes.isPending ? <Skeleton className="h-32 m-4"/> :
          plan.isError ? <p className="p-5 text-sm">任务状态未知，请刷新后核对。</p> :
          <CurrentTask key={plan.data?.id} campaign={plan.data} hasResume={hasResume} ready={ready.isSuccess ? ready.data : undefined}/>}
        <Quota health={health.isSuccess ? health.data : undefined} ready={ready.isSuccess ? ready.data : undefined} plan={plan.data}/>
      </section>
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_340px] xl:grid-cols-[minmax(0,1fr)_384px] gap-4 lg:gap-5 items-start">
        <div className="order-2 lg:order-1 min-w-0">
          {resumes.isSuccess && !hasResume && !plan.data ? <GettingStarted/> : <DeliveryQueue preview/>}
        </div>
        <div className="order-1 lg:order-2 min-w-0"><ConversationPriority campaign={plan.isSuccess ? plan.data : undefined}/></div>
      </div>
    </div>
  )
}
