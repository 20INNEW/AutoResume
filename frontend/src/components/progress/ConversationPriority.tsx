import { ArrowUpRight, Hand, MessageSquareText, MessagesSquare } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '@/api/client'
import { Button, Skeleton, StatusDot } from '@/components/ui/primitives'
import { canFollow, needsHandoff, resumeRequestsOnly, syncBlocked, watchLabel } from '@/lib/boss'
import { formatTime } from '@/lib/utils'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { ApplyCampaign, BossConversation, BossSyncStatus } from '@/types/api'

function followLabel(sync?: BossSyncStatus, campaign?: ApplyCampaign | null) {
  if (!sync) return '巡检状态未知'
  if (sync.is_syncing) return '正在同步消息'
  if (syncBlocked(sync)) return sync.last_sync_message || '上次同步未完成'
  if (!sync.auto_sync_enabled) return watchLabel(sync)
  if (!sync.last_synced_at) return '等待首次同步'
  if (canFollow(campaign, sync)) return '授权内自动回复'
  if (resumeRequestsOnly(campaign, sync)) return '仅授权当日按需发简历，不自动回复普通消息'
  return '仅同步，未开启自动回复'
}

function ChatRow({ chat, pending, take, busy }: {
  chat: BossConversation; pending: boolean; take: () => void; busy: boolean
}) {
  const select = useWorkbenchStore(s => s.setSelectedChatId)
  const go = useWorkbenchStore(s => s.setActiveTab)
  const open = () => { select(String(chat.id)); go('boss') }
  return (
    <div className="flex gap-3 items-center py-3.5">
      <button className="flex-1 text-left min-w-0 group" onClick={open}>
        <div className="flex gap-2 items-baseline">
          <span className="font-semibold text-sm truncate group-hover:text-accent">{chat.company_name || chat.hr_name}</span>
          <span className="text-xs text-ink-muted shrink-0">{formatTime(chat.updated_at)}</span>
        </div>
        <p className="truncate text-[13px] text-ink-secondary mt-1">{[chat.job_title, chat.hr_name].filter(Boolean).join(' · ')}</p>
        <p className="line-clamp-2 mt-1.5 text-[13px] leading-5 break-words">
          {pending && chat.handoff_reason || chat.last_message_preview || chat.conversation_summary || '查看会话'}
        </p>
      </button>
      {pending && chat.autopilot_enabled ?
        <Button size="sm" disabled={busy} onClick={take}>接管</Button> :
        <button className="text-link py-2" onClick={open}>{pending ? '去接管' : '查看'}</button>}
    </div>
  )
}

export function ConversationPriority({ campaign }: { campaign?: ApplyCampaign | null }) {
  const go = useWorkbenchStore(s => s.setActiveTab)
  const select = useWorkbenchStore(s => s.setSelectedChatId)
  const client = useQueryClient()
  const chats = useQuery({ queryKey: ['boss-conversations'], queryFn: () => api.listBossConversations() })
  const syncQuery = useQuery({ queryKey: ['boss-sync-status'], queryFn: api.getBossSyncStatus, refetchInterval: 15_000 })
  const sync = syncQuery.isError ? undefined : syncQuery.data
  const takeover = useMutation({
    mutationFn: async (id: string) => {
      const result = await api.updateBossConversationAutopilot(id, { autopilot_enabled: false })
      if (!result.updated || !result.conversation || String(result.conversation.id) !== id || result.conversation.autopilot_enabled) {
        throw new Error('接管未确认，请在会话中核对跟进状态。')
      }
      return id
    },
    onSuccess: async id => {
      await client.invalidateQueries({ queryKey: ['boss-conversations'] })
      client.invalidateQueries({ queryKey: ['boss-sync-status'] })
      if (useWorkbenchStore.getState().activeTab === 'home') {
        select(id)
        go('boss')
      }
    },
  })
  const latest = [...(chats.data ?? [])].sort((a, b) => b.updated_at.localeCompare(a.updated_at))
  const priority = latest.filter(needsHandoff)
  const recent = latest.filter(c => !needsHandoff(c))
  const all = () => { select(null); go('boss') }
  return (
    <aside className="space-y-4 min-w-0">
      <section className="panel px-4 sm:px-5">
        <div className="flex items-center justify-between py-4 border-b border-line bg-amber-500/[.05] -mx-4 sm:-mx-5 px-4 sm:px-5 rounded-t-2xl">
          <h2 className="flex items-center gap-2 font-semibold"><Hand size={18} className="text-[var(--status-warn)]"/>待我接管
            {chats.isSuccess && <span className="rounded-md bg-amber-500/10 px-2 text-[var(--status-warn)] text-sm tabular-nums">{priority.length}</span>}
          </h2>
          <button className="text-link" onClick={all}>全部会话<ArrowUpRight size={14}/></button>
        </div>
        {chats.isError ? <p role="alert" className="py-4 text-sm text-[var(--status-err)]">会话加载失败：{chats.error.message}</p> :
          chats.isPending ? <Skeleton className="h-20 my-4"/> :
          priority.length === 0 ? <p className="text-[13px] py-5 text-ink-secondary">暂无待接管会话。换微信和约面邀请会在这里提醒你。</p> :
          <div className="divide-y divide-line">
            {priority.slice(0, 4).map(c => <ChatRow key={c.id} chat={c} pending busy={takeover.isPending}
              take={() => takeover.mutate(String(c.id))}/>)}
            {priority.length > 4 && <button className="text-link w-full py-3" onClick={all}>还有 {priority.length - 4} 条待处理</button>}
          </div>}
        {takeover.isError && <p role="alert" className="text-sm pb-3 text-[var(--status-err)]">{takeover.error.message}</p>}
      </section>
      <section className="panel px-4 sm:px-5">
        <h2 className="flex items-center gap-2 font-semibold pt-4 pb-3">
          <MessagesSquare size={18} className="text-accent"/>消息跟进
        </h2>
        <div className="rounded-xl bg-canvas px-3 py-3 space-y-1.5 text-[13px] mb-3">
          <div className="flex items-center gap-2">
            <StatusDot tone={!sync || syncBlocked(sync) || sync.watch_status === 'blocked' ? 'warn' : sync.is_syncing ? 'accent' : sync.auto_sync_enabled && sync.last_synced_at ? 'ok' : 'neutral'}/>
            <span className="break-words min-w-0">{syncQuery.error?.message || followLabel(sync, campaign)}</span>
          </div>
          {sync && <p className="text-xs text-ink-muted" title={sync.watch_message}>
            {sync.last_synced_at ? '上次同步 ' + formatTime(sync.last_synced_at) : '暂无同步记录'}
            {sync.auto_sync_enabled && ' · ' + watchLabel(sync)}
            {sync.auto_sync_enabled && sync.interval_minutes > 0 && ' · 每 ' + sync.interval_minutes + ' 分钟巡检'}
          </p>}
        </div>
        {chats.isSuccess && recent.length > 0 && <div className="divide-y divide-line">
          {recent.slice(0, 3).map(c => <ChatRow key={c.id} chat={c} pending={false} busy={false} take={all}/>)}
        </div>}
        <button className="text-link w-full border-t border-line py-3" onClick={all}><MessageSquareText size={14}/>查看消息与跟进设置</button>
      </section>
    </aside>
  )
}
