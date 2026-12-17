import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertCircle, MessagesSquare, RefreshCw, Search, SlidersHorizontal } from 'lucide-react'
import { api } from '@/api/client'
import { ChatDetails, InboxScope, origins } from '@/components/inbox/InboxScope'
import { ConversationPane } from '@/components/inbox/ConversationPane'
import { FollowupPreferences } from '@/components/inbox/FollowupPreferences'
import { chatLabel, handlesResumeRequests, isClosed, lastMessage, onPlatformOnly, recipient, syncIssue } from '@/components/inbox/conversation'
import { Button, Input, Skeleton, StatusDot } from '@/components/ui/primitives'
import { canFollow, needsHandoff, resumeRequestsOnly, watchLabel } from '@/lib/boss'
import { cn, formatTime, parseIsoDate } from '@/lib/utils'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { BossConversation } from '@/types/api'

const filters = ['全部', '未读', '待回复', '跟进中', '需人工', '待核实', '已接管', '已结束'] as const
type Filter = typeof filters[number]

function matches(chat: BossConversation, filter: Filter, requestCampaignId?: string) {
  if (filter === '未读') return !!chat.unread
  if (filter === '待回复') return chat.inbox_stage === 'pending'
  if (filter === '待核实') return chat.next_action === 'verify_delivery'
  if (filter === '已结束') return isClosed(chat)
  if (filter === '全部') return true
  if (filter === '需人工') return needsHandoff(chat)
  if (handlesResumeRequests(chat, requestCampaignId)) return filter === '跟进中'
  if (filter === '已接管') return chat.source ? chat.goal_status==='paused_by_user' : !chat.autopilot_enabled && !needsHandoff(chat) && !isClosed(chat)
  return chat.autopilot_enabled && !needsHandoff(chat) && !isClosed(chat) && !onPlatformOnly(chat)
}

function compare(a: BossConversation, b: BossConversation) {
  return Number(b.inbox_stage==='pending')-Number(a.inbox_stage==='pending') || Number(needsHandoff(b)) - Number(needsHandoff(a)) ||
    Number(b.needs_attention) - Number(a.needs_attention) ||
    (b.message_time || (parseIsoDate(b.updated_at)?.getTime() ?? 0)/1000) - (a.message_time || (parseIsoDate(a.updated_at)?.getTime() ?? 0)/1000)
}

function ConversationList({ rows, active, canAutomate, requestCampaignId }: {
  rows: BossConversation[]
  active?: BossConversation
  canAutomate: boolean
  requestCampaignId?: string
}) {
  const select = useWorkbenchStore((s) => s.setSelectedChatId)
  const [filter, setFilter] = useState<Filter>('全部')
  const [source, setSource] = useState('')
  const [search, setSearch] = useState('')
  const selected = useRef<HTMLButtonElement>(null)
  const query = search.toLowerCase().trim()
  const visible = rows.filter((chat) => (!source || source === chat.source) && matches(chat, filter, requestCampaignId) && (
    !query || (recipient(chat) + ' ' + lastMessage(chat)).toLowerCase().includes(query)
  ))
  const attention = rows.filter(needsHandoff).length

  useEffect(() => {
    selected.current?.scrollIntoView({ block: 'nearest' })
  }, [active?.id])

  return (
    <aside className={cn('h-full min-h-0 w-full flex-col bg-surface md:w-[clamp(318px,29vw,430px)] md:border-r border-line',
      active ? 'hidden md:flex' : 'flex')}>
      <div className="space-y-3 border-b border-line px-4 pb-2 pt-4">
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-2.5 size-4 text-ink-muted" />
          <Input type="search" placeholder="搜索公司、职位、招聘人" aria-label="搜索会话"
            value={search} onChange={(event) => setSearch(event.target.value)} className="h-9 bg-canvas pl-9 text-sm" />
        </div>
        {rows.some(c=>c.source) && <select aria-label="会话来源" className="w-full bg-surface text-[13px] text-ink-secondary" value={source} onChange={e=>setSource(e.target.value)}>
          <option value="">全部来源</option>
          {Object.entries(origins).map(([v,k])=><option key={v} value={v}>{k}</option>)}
        </select>}
        <nav className="grid grid-cols-4 gap-1" aria-label="会话分组">
          {filters.map((label) => (
            <button key={label} aria-pressed={filter === label} onClick={() => setFilter(label)}
              className={cn('rounded-lg px-0.5 py-1.5 text-[13px] font-medium whitespace-nowrap',
                filter === label ? 'bg-accent-soft text-accent' : 'text-ink-secondary hover:bg-muted')}>
              {label === '跟进中' ? (canAutomate || requestCampaignId ? '可跟进' : '待跟进') : label}
              {label === '需人工' && attention > 0 && (
                <span className="ml-1 text-[var(--status-warn)] tabular-nums">{attention}</span>
              )}
            </button>
          ))}
        </nav>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {!visible.length && (
          <p className="px-4 py-10 text-center text-sm text-ink-muted">
            {query ? '没有匹配的会话' : '这个分组暂无会话'}
          </p>
        )}
        {visible.map((chat) => {
          const chosen = String(active?.id) === String(chat.id)
          const handoff = needsHandoff(chat)
          const label = filter === '跟进中' && !canAutomate && !handlesResumeRequests(chat, requestCampaignId)
            ? '待跟进' : chatLabel(chat, requestCampaignId)
          return (
            <button key={chat.id} aria-current={chosen} title={recipient(chat)}
              ref={chosen ? selected : undefined} onClick={() => select(String(chat.id))}
              className={cn('block w-full border-b border-line px-4 py-3.5 text-left transition-colors',
                chosen ? 'bg-accent-soft shadow-[inset_3px_0_var(--accent)]' : 'hover:bg-surface-hover')}>
              <div className="flex items-center gap-2">
                {handoff && <StatusDot tone="warn" />}
                <span className="truncate text-[15px] font-semibold">{chat.company_name || chat.hr_name}</span>
                <span className="ml-auto shrink-0 text-xs tabular-nums text-ink-muted">{chat.message_time ? formatTime(new Date(chat.message_time*1000).toISOString()) : chat.source ? '' : formatTime(chat.updated_at)}</span>
              </div>
              <div className="mt-1 flex items-center gap-2 text-[13px]">
                <span className="min-w-0 truncate text-ink-secondary">{[chat.job_title, chat.hr_name].filter(Boolean).join(' · ')}</span>
                <span className={cn('ml-auto shrink-0 font-medium',
                  handoff ? 'text-[var(--status-warn)]' : chosen ? 'text-accent' : 'text-ink-secondary')}>
                  {chat.unread ? '● ' : ''}{chat.inbox_stage==='pending'?'待回复':chat.source && !canAutomate && !handoff && !isClosed(chat) && chat.goal_status!=='paused_by_user'?'仅同步':label}
                </span>
              </div>
              <p className="mt-1 truncate text-[13px] text-ink-muted">{lastMessage(chat) || '暂无消息内容'}</p>
            </button>
          )
        })}
      </div>
    </aside>
  )
}

export function BossInboxView() {
  const client = useQueryClient()
  const pushToast = useWorkbenchStore((s) => s.pushToast)
  const selectedId = useWorkbenchStore((s) => s.selectedChatId)
  const select = useWorkbenchStore((s) => s.setSelectedChatId)
  const [showPrefs, setShowPrefs] = useState(false)
  const chats = useQuery({
    queryKey: ['boss-conversations'], queryFn: () => api.listBossConversations(), refetchInterval: 15_000,
  })
  const sync = useQuery({
    queryKey: ['boss-sync-status'], queryFn: api.getBossSyncStatus, refetchInterval: 15_000,
  })
  const campaign = useQuery({
    queryKey: ['active-campaign'], queryFn: api.getActiveCampaign, refetchInterval: 20_000,
  })
  // Freeze list order while reading: archive writes update updated_at, not message order.
  const order = useRef(new Map<string,number>())
  const rows = useMemo(() => {
    const current = [...(chats.data ?? [])].sort(compare)
    for (const row of current) if (!order.current.has(String(row.id))) order.current.set(String(row.id),order.current.size)
    return current.sort((a,b)=>order.current.get(String(a.id))!-order.current.get(String(b.id))!)
  }, [chats.data])
  // A filter or incoming event must never replace the recipient, including after a takeover.
  const active = rows.find((chat) => String(chat.id) === selectedId)
  useEffect(() => {
    if (selectedId === null && rows.length && window.matchMedia('(min-width: 768px)').matches) {
      select(String(rows[0].id))
    }
  }, [selectedId, rows, select])

  const scan = useMutation({
    mutationFn: async () => {
      const result = await api.scanBossChats({ processPending: false, runAutopilot: false })
      const data = (result ?? {}) as Record<string, unknown>
      if (!['ok', 'no_change'].includes(String(data.status))) {
        throw new Error(String(data.message || data.block_reason || '同步未完成，请在 BOSS 直聘检查登录状态。'))
      }
      return String(data.message || '')
    },
    onSuccess: (message) => {
      if (message) pushToast({ level: 'info', title: '同步会话', message })
    },
    onError: (error) => pushToast({ level: 'error', title: '同步未完成', message: error.message }),
    onSettled: async () => {
      await Promise.all(['boss-conversations', 'boss-sync-status', 'health'].map((key) =>
        client.invalidateQueries({ queryKey: [key] })))
    },
  })

  const status = sync.data
  const lastSync = status?.last_success ? new Date(status.last_success*1000) : parseIsoDate(status?.last_synced_at)
  const refreshing = status?.is_syncing || scan.isPending
  const loadError = chats.error || sync.error
  const issue = syncIssue(status)
  const blocked = !!loadError || !status || !!issue
  const authorized = !!(campaign.isSuccess && campaign.data?.authorized && !campaign.data.dry_run)
  const full = status?.sync_scope === 'all'
  const canAutomate = authorized && !blocked && (full ? !!status.inbox_authorized && status.auto_sync_enabled && status.reply_mode!=='draft_only' : canFollow(campaign.data, status))
  const requestOnly = !full && authorized && !blocked && resumeRequestsOnly(campaign.data, status)
  const requestCampaignId = requestOnly ? campaign.data?.id : undefined
  const needsAuth = '同步前请在投递方案中正式授权'
  const statusLabel = full && status.auto_sync_enabled && !issue && !loadError
    ? (status.watch_status==='fallback'?'定时巡检 · '+status.fallback_seconds+' 秒':'后台同步中')
    : loadError ? '状态不可用' : !status ? '正在读取巡检状态' : watchLabel(status) +
    (refreshing ? ' · 正在同步' : issue ? ' · 巡检需处理' :
      status.auto_sync_enabled && status.interval_minutes > 0 ? ' · 每 ' + status.interval_minutes + ' 分钟巡检' : '')
  const mode = campaign.isError || campaign.isPending ? '授权待核实'
    : !authorized ? needsAuth : blocked ? '回复状态待核实'
    : canAutomate ? '已授权常规自动回复'
    : requestOnly ? '仅授权当日按需发简历，普通问题由你回复' : '自动回复未启用'

  return (
    <div className="mx-auto flex h-full min-h-[480px] max-w-[1550px] flex-col text-sm md:min-h-[520px] md:px-5 md:pb-5 lg:px-8 lg:pb-6">
      <div className={cn('flex shrink-0 flex-wrap items-center justify-between gap-3 px-4 py-3 md:px-0 md:py-5', active && 'max-md:hidden')}>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
          <h1 className="text-xl font-semibold tracking-tight">BOSS 会话</h1>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] tabular-nums text-ink-secondary">
            <span className="inline-flex items-center gap-2" title={sync.isError ? undefined : status?.watch_message}>
              <StatusDot tone={loadError || issue || status?.watch_status === 'blocked' ? 'warn' : refreshing ? 'accent' : 'neutral'}
                pulse={!full && !!refreshing} />
              {statusLabel}
            </span>
            {status && !sync.isError && (
              <span>{lastSync ? '上次同步 ' + lastSync.toLocaleString('zh-CN', {
                month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
              }) : '尚无同步记录'}</span>
            )}
            <span>{mode}</span>
          </div>
        </div>
        <div className="flex gap-2">
          <Button variant="ghost" disabled={!status || sync.isError} onClick={() => setShowPrefs(true)}>
            <SlidersHorizontal className="size-4" />跟进设置
          </Button>
          <Button className="bg-surface" loading={scan.isPending} disabled={!authorized || !!refreshing}
            title={authorized ? '只同步会话，不触发自动回复或发简历' : needsAuth} onClick={() => scan.mutate()}>
            {!scan.isPending && <RefreshCw className="size-3.5" />}同步会话
          </Button>
        </div>
      </div>
      {authorized && status && campaign.data && <InboxScope status={status} token={campaign.data.confirmation_token} chats={rows}/>}
      {(loadError || issue || campaign.error) && (
        <div role="alert" className="mb-2 flex max-h-20 shrink-0 items-center gap-2 overflow-y-auto px-4 text-[13px] text-[var(--status-warn)] md:px-0">
          <AlertCircle className="size-4 shrink-0" />
          <span className="break-words">{loadError ? '无法刷新，当前数据可能已过期：' + loadError.message
            : issue || '无法核实自动回复授权：' + campaign.error?.message}</span>
          {(loadError || campaign.error) && (
            <Button size="xs" onClick={() => { chats.refetch(); sync.refetch(); campaign.refetch() }}>重试</Button>
          )}
        </div>
      )}
      <div className="flex min-h-0 flex-1 overflow-hidden border-line bg-surface max-md:border-t md:rounded-2xl md:border">
        {chats.isPending ? (
          <div className="w-full space-y-3 p-5">
            <Skeleton className="h-10 w-1/3" /><Skeleton className="h-40" />
          </div>
        ) : !rows.length ? (
          <div className="m-auto space-y-2 p-5 text-center">
            <MessagesSquare className="mx-auto mb-4 size-8 text-ink-muted" />
            <p className="text-base font-medium">{chats.isError ? '会话列表加载失败' : '暂无已同步的会话'}</p>
            <p className="text-ink-secondary">{chats.isError ? '请重试后再查看消息。'
              : authorized ? '点击「同步会话」，从 BOSS 直聘读取消息。' : '完成正式授权后可同步 BOSS 会话。'}</p>
          </div>
        ) : (
          <>
            <ConversationList rows={rows} active={active} canAutomate={canAutomate} requestCampaignId={requestCampaignId} />
            {active ? (
              <div className="min-w-0 flex-1">
                <ConversationPane key={JSON.stringify([active.id, active.external_chat_id])} chat={active}
                  requestCampaignId={requestCampaignId}
                  canSync={authorized && (full ? !!status.auto_sync_enabled : !refreshing)} canAutomate={canAutomate}
                  blocked={blocked || (!full && !!refreshing)} unavailable={chats.isError} />
              </div>
            ) : (
              <p className="m-auto hidden text-ink-secondary md:block">
                {selectedId ? '这条会话不在当前列表，请重新选择。' : '请选择一条会话'}
              </p>
            )}
            {active && full && <ChatDetails chat={active}/>}
          </>
        )}
      </div>
      {showPrefs && status && (
        <FollowupPreferences status={status} onDismiss={() => setShowPrefs(false)} />
      )}
    </div>
  )
}
