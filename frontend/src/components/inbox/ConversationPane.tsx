import { useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertCircle, ChevronLeft, Hand, History, MessageSquareText, RotateCcw } from 'lucide-react'
import { api } from '@/api/client'
import { Button } from '@/components/ui/primitives'
import { needsHandoff } from '@/lib/boss'
import { cn, formatTime } from '@/lib/utils'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { BossConversation, BossThreadMessage } from '@/types/api'
import { BossChatLink } from './BossChatLink'
import { chatLabel, handlesResumeRequests, isClosed, messageVersion, onPlatformOnly, recipient } from './conversation'
import { InboxDialog } from './InboxDialog'
import { ReplyComposer } from './ReplyComposer'

interface ConversationPaneProps {
  chat: BossConversation
  requestCampaignId?: string
  canAutomate: boolean
  canSync: boolean
  blocked: boolean
  unavailable: boolean
}

function Message({ message }: { message: BossThreadMessage }) {
  const own = message.sender === 'me'
  const text = message.text || {
    resume_sent: '已发简历',
    resume_request: '索要简历',
    wechat_request: '申请交换微信',
    wechat_exchanged: '已换微信',
    interview_card: '面试邀请',
  }[message.msg_type as string] || '请在 BOSS 直聘查看这条消息'
  if (message.sender === 'system' || message.msg_type === 'system_card') {
    return <p className="text-center text-[13px] text-ink-muted break-words">{text}</p>
  }
  return (
    <div className={cn('flex flex-col gap-1', own ? 'items-end' : 'items-start')}>
      <span className="px-1 text-xs text-ink-muted">
        {own ? '我方' : '招聘方'}{message.time && ' · ' + formatTime(message.time)}
      </span>
      <div className={cn(
        'max-w-[88%] md:max-w-[77%] rounded-2xl px-4 py-2.5 leading-relaxed whitespace-pre-wrap break-words',
        own ? 'bg-accent-soft rounded-tr-sm' : 'bg-surface border border-line rounded-tl-sm'
      )}>{text}</div>
    </div>
  )
}

export function ConversationPane({ chat, requestCampaignId, canAutomate, canSync, blocked, unavailable }: ConversationPaneProps) {
  const query = useQueryClient()
  const pushToast = useWorkbenchStore((s) => s.pushToast)
  const select = useWorkbenchStore((s) => s.setSelectedChatId)
  const [resumeVersion, setResumeVersion] = useState<string | null>(null)
  const thread = useRef<HTMLDivElement>(null)
  const atBottom = useRef(true)
  const [history,setHistory] = useState<BossThreadMessage[]>([])
  const [before,setBefore] = useState<number>()
  const [more,setMore] = useState(true)
  const older = useMutation({
    mutationFn:()=>api.inboxHistory(String(chat.id),before),
    onSuccess: page=>{
      const height = thread.current?.scrollHeight || 0
      atBottom.current=false
      const items=before==null ? page.items.slice(0,Math.max(0,page.items.length-chat.thread_messages.length)) : page.items
      setHistory(old=>[...items,...old])
      setBefore(page.items[0]?.ordinal)
      setMore(page.has_more)
      requestAnimationFrame(()=>{if(thread.current) thread.current.scrollTop+=thread.current.scrollHeight-height})
    }
  })
  const [showLatest, setShowLatest] = useState(false)
  const version = messageVersion(chat)
  const closed = isClosed(chat)
  const platform = onPlatformOnly(chat)
  const handoff = needsHandoff(chat)
  const requestOnly = handlesResumeRequests(chat, requestCampaignId)
  const owned = !chat.autopilot_enabled && !requestOnly
  const last = chat.thread_messages.at(-1)
  const preview = chat.last_message_preview.trim()
  const otherPreview = last && preview && !preview.includes(last.text) && !last.text.includes(preview)
  const canReturn = owned && canAutomate && !blocked && (!handoff || !!chat.source) && !platform && !closed
  const details = chat.interview_details
  const appointment = [details.round, details.time, details.format, details.platform, details.meeting_link].filter(Boolean).join(' · ')

  function scrollLatest() {
    if (thread.current) thread.current.scrollTop = thread.current.scrollHeight
    setShowLatest(false)
    atBottom.current = true
  }

  useEffect(() => {
    if (atBottom.current) scrollLatest()
    else setShowLatest(true)
  }, [version, chat.thread_messages.length])

  useEffect(() => {
    const node = thread.current
    if (!node) return
    // Keep the newest message above the composer when a toolbar or keyboard resizes the pane.
    const observer = new ResizeObserver(() => {
      if (atBottom.current) node.scrollTop = node.scrollHeight
    })
    observer.observe(node)
    return () => observer.disconnect()
  }, [])

  const ownership = useMutation({
    mutationFn: async (enable: boolean) => {
      const result = await api.updateBossConversationAutopilot(chat.id, { autopilot_enabled: enable })
      const updated = result.conversation
      if (!result.updated || !updated || String(updated.id) !== String(chat.id) ||
          updated.external_chat_id !== chat.external_chat_id || updated.autopilot_enabled !== enable ||
          (!enable && requestOnly && updated.goal_status !== 'paused_by_user')) {
        throw new Error('接管状态未确认，请刷新会话后检查。')
      }
      return updated
    },
    onSuccess: (updated, enable) => {
      if (updated) {
        query.setQueryData<BossConversation[]>(['boss-conversations'], (rows) =>
          rows?.map((item) => String(item.id) === String(chat.id) ? updated : item))
      }
      setResumeVersion(null)
      pushToast({ level: 'success', title: enable ? '已交回 AI' : '已接管此会话', message: recipient(chat) })
    },
    onError: (error) => {
      setResumeVersion(null)
      pushToast({ level: 'error', title: recipient(chat), message: error.message })
    },
    onSettled: async () => {
      query.invalidateQueries({ queryKey: ['boss-sync-status'] })
      query.invalidateQueries({ queryKey: ['health'] })
      await query.invalidateQueries({ queryKey: ['boss-conversations'] })
    },
  })

  const fetchThread = useMutation({
    mutationFn: async () => {
      const result = await api.fetchBossThread(chat.id)
      if (!['ok', 'no_change', 'success', 'synced', 'completed'].includes(result.status) || result.block_reason) {
        throw new Error(result.block_reason || (result.status === 'awaiting_human'
          ? '请在 BOSS 直聘完成登录或验证' : '未确认同步成功，请在 BOSS 直聘查看最新对话。'))
      }
    },
    onSuccess: () => { if (chat.source) pushToast({level:'info', title:'已排队定位原会话',message:'核实后将在 Ego 聊天页保留 30 秒'}) },
    onError: (error) => pushToast({ level: 'error', title: recipient(chat), message: error.message }),
    onSettled: () => query.invalidateQueries({ queryKey: ['boss-conversations'] }),
  })

  return (
    <section className="flex h-full min-h-0 min-w-0 flex-col bg-canvas">
      <header className="shrink-0 border-b border-line bg-surface px-4 py-3 md:px-6 md:py-4">
        <div className="flex items-center gap-2 md:gap-3">
          <button aria-label="返回会话列表" className="rounded-md p-1 hover:bg-muted md:hidden" onClick={() => select(null)}>
            <ChevronLeft className="size-5" />
          </button>
          <div className="min-w-0 flex-1" title={recipient(chat)}>
            <h2 className="truncate text-base font-semibold">{chat.company_name} · {chat.hr_name}</h2>
            <p className="mt-0.5 truncate text-[13px] text-ink-secondary">{chat.job_title || '未标注岗位'}</p>
          </div>
          <Button variant="ghost" aria-label="同步对话" title="从 BOSS 直聘读取这条对话"
            loading={fetchThread.isPending} disabled={ownership.isPending || !canSync}
            onClick={() => fetchThread.mutate()} className="px-2">
            <History className="size-4" /><span className="hidden lg:inline">同步对话</span>
          </Button>
          {chat.source && !closed && !canAutomate && chat.goal_status==='active' && <Button size="xs" disabled={unavailable||ownership.isPending} onClick={()=>ownership.mutate(false)}>排除托管</Button>}
          {!closed && !owned && (
            <Button variant="primary" loading={ownership.isPending} disabled={unavailable}
              aria-label={requestOnly ? '暂停此会话按需发简历并接管' : '接管此会话'}
              title={requestOnly ? '暂停这条会话的按需发送，其他会话不受影响' : '只停用此会话的 AI 自动跟进'}
              onClick={() => ownership.mutate(false)}>
              <Hand className="size-4" />{requestOnly ? '暂停并接管' : <span>接管<span className="hidden sm:inline">此会话</span></span>}
            </Button>
          )}
          {canReturn && (
            <Button disabled={fetchThread.isPending || ownership.isPending}
              onClick={() => setResumeVersion(version)}>
              <RotateCcw className="size-3.5" />交回 AI
            </Button>
          )}
        </div>
        <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-ink-secondary">
          <span className={cn('font-medium', (owned || requestOnly) && !closed && 'text-accent')}>{chatLabel(chat, requestCampaignId)}</span>
          {owned && handoff && !closed && <span>此会话自动跟进已暂停</span>}
          {chat.source && <button className="text-accent hover:underline" disabled={!canSync||fetchThread.isPending} onClick={()=>fetchThread.mutate()}>在 Ego 查看原会话</button>}
          <span>{chat.resume_sent ? '简历已发送' : '暂无简历发送凭证'}</span>
          {chat.auto_reply_count > 0 && (
            <span>AI 已回复 {chat.auto_reply_count} 次{chat.last_auto_reply_at && ' · ' + formatTime(chat.last_auto_reply_at)}</span>
          )}
        </div>
      </header>
      {(handoff || platform || chat.handoff_reason) && !closed && (
        <div className="flex max-h-[20%] shrink-0 items-start gap-2 overflow-y-auto border-b border-line bg-surface px-4 py-3 md:px-6">
          <AlertCircle className="mt-0.5 size-4 shrink-0 text-[var(--status-warn)]" />
          <div className="text-[13px] leading-5 break-words">
            <p className="font-medium">
              {chat.handoff_reason || (platform ? '换微信和约面试需本人处理' : '这条对话需要你确认')}
            </p>
            <p className="text-ink-secondary">
              {platform ? <>请本人选择对应会话，核对招聘人和岗位后办理。 <BossChatLink /></>
                : owned ? '已暂停这条对话的自动跟进。' : '接管后可自行回复，其他会话不受影响。'}
            </p>
          </div>
        </div>
      )}
      <div className="relative min-h-0 flex-1">
        <div ref={thread} className="h-full space-y-4 overflow-y-auto px-4 py-5 md:px-6"
          onScroll={(event) => {
            const node = event.currentTarget
            atBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 48
            if (atBottom.current) setShowLatest(false)
          }}>
          {!!chat.last_checked && more && chat.turn_count>chat.thread_messages.length && <div className="text-center">
            <Button size="xs" loading={older.isPending} onClick={()=>older.mutate()}>加载更早消息</Button>
            {older.error && <p>{older.error.message}</p>}</div>}
          {history.map((message,i)=><Message key={'older-'+i} message={message}/>)}
          {chat.conversation_summary && (
            <p className="text-[13px] leading-5 text-ink-secondary break-words">摘要 · {chat.conversation_summary}</p>
          )}
          {chat.thread_messages.map((message, index) =>
            <Message key={message.mid || index} message={message} />)}
          {(!last || otherPreview) && (
            <div className="space-y-2 rounded-xl border border-line bg-surface p-4">
              <p className="text-[13px] text-ink-muted">{last ? '列表预览与已读对话不同' : '最近一条消息'}</p>
              <p className="whitespace-pre-wrap break-words">{chat.last_message_preview || '暂无消息内容'}</p>
              <button className="text-[13px] font-medium text-accent hover:underline"
                disabled={fetchThread.isPending || !canSync || ownership.isPending} onClick={() => fetchThread.mutate()}>
                同步完整对话
              </button>
            </div>
          )}
          {chat.interview_scheduled && appointment && (
            <p className="break-all rounded-lg border border-line bg-surface p-3">面试安排 · {appointment}</p>
          )}
          {chat.wechat_exchanged && chat.hr_wechat && (
            <p className="break-all rounded-lg border border-line bg-surface p-3">对方微信 · {chat.hr_wechat}</p>
          )}
        </div>
        {showLatest && (
          <button className="absolute bottom-3 right-5 rounded-full bg-surface px-3 py-1.5 text-[13px] text-accent shadow-md"
            onClick={scrollLatest}>查看最新消息 ↓</button>
        )}
      </div>
      {!closed && (owned ? (
        <ReplyComposer chat={chat} blocked={unavailable || ownership.isPending || fetchThread.isPending} />
      ) : (
        <div className="flex items-center gap-2 border-t border-line bg-surface px-4 py-4 text-[13px] text-ink-secondary md:px-6">
          <MessageSquareText className="size-4 shrink-0" />
          {requestOnly ? '仅在 HR 明确索要时发简历，普通问题由你回复。' : canAutomate && !handoff && !platform ? '本轮已授权常规自动回复。' : ''}
          接管后可起草回复，复制到 BOSS 直聘手动发送。
        </div>
      ))}
      {resumeVersion && (
        <InboxDialog title="交回 AI 跟进？" busy={ownership.isPending} onDismiss={() => setResumeVersion(null)}>
          <p className="break-words font-medium">{recipient(chat)}</p>
          <p className="my-3 text-ink-secondary">将按本轮授权恢复普通回复。不会发送你的草稿，换微信和约面试仍由你处理。</p>
          {(!canReturn || version !== resumeVersion) && <p role="alert">会话状态已变化，请重新核对。</p>}
          <div className="mt-4 flex justify-end gap-2">
            <Button onClick={() => setResumeVersion(null)} disabled={ownership.isPending}>取消</Button>
            <Button variant="primary" disabled={!canReturn || version !== resumeVersion}
              loading={ownership.isPending} onClick={() => ownership.mutate(true)}>确认交回</Button>
          </div>
        </InboxDialog>
      )}
    </section>
  )
}
