import { useEffect, useRef, useState } from 'react'
import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Copy, Eye, Sparkles } from 'lucide-react'
import { api } from '@/api/client'
import { VoiceInput } from '@/components/chat/VoiceInput'
import { Button, Textarea } from '@/components/ui/primitives'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { BossConversation } from '@/types/api'
import { BossChatLink } from './BossChatLink'
import { InboxDialog } from './InboxDialog'
import { isClosed, messageVersion, onPlatformOnly, recipient } from './conversation'

interface Draft {
  text: string
  version: string
}

interface Review extends Draft {
  to: string
}

function duplicate(chat: BossConversation, text: string) {
  const last = chat.thread_messages.at(-1)
  return (chat.last_message_sender === 'me' && chat.last_message_preview.trim() === text) ||
    (last?.sender === 'me' && last.text.trim() === text)
}

// One in-memory draft per recipient. No localStorage, no automatic selection of an AI reply.
export function ReplyComposer({ chat, blocked }: { chat: BossConversation; blocked: boolean }) {
  const query = useQueryClient()
  const [review, setReview] = useState<Review | null>(null)
  const preview = useRef<HTMLTextAreaElement>(null)
  const mounted = useRef(false)
  const key = ['boss-local-draft', String(chat.id), chat.external_chat_id]
  const cache = useQuery<Draft>({ queryKey: key, queryFn: skipToken, gcTime: 30 * 60_000 })
  const [draft, setDraft] = useState(cache.data)
  const version = messageVersion(chat)
  const text = draft?.text ?? ''
  const stale = !!text && draft?.version !== version
  const repeated = !!text.trim() && duplicate(chat, text.trim())
  const changed = blocked || stale || repeated || review?.version !== version || review?.text !== text.trim()

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  function saveDraft(value: Draft) {
    query.setQueryData(key, value)
    setDraft(value)
  }

  function edit(value: string) {
    if (review) return
    saveDraft({ text: value, version: stale && draft ? draft.version : version })
  }

  const copy = useMutation({
    retry: false,
    mutationFn: async (snapshot: Review) => {
      const list = await api.listBossConversations()
      const sameObject = (item: BossConversation) => String(item.id) === String(chat.id)
      const current = list.find(sameObject)
      const cached = query.getQueryData<BossConversation[]>(['boss-conversations'])?.find(sameObject)
      const unchanged = (item?: BossConversation) => item && !item.autopilot_enabled &&
        !isClosed(item) && messageVersion(item) === snapshot.version && !duplicate(item, snapshot.text)
      if (!mounted.current || useWorkbenchStore.getState().selectedChatId !== String(chat.id) ||
          !unchanged(current) || !unchanged(cached) ||
          query.getQueryData<Draft>(key)?.text.trim() !== snapshot.text) {
        throw new Error('会话、接管状态或草稿已变化，未复制。请返回核对。')
      }
      try {
        await navigator.clipboard.writeText(snapshot.text)
        return 'copied'
      } catch {
        preview.current?.focus()
        preview.current?.select()
        return 'manual'
      }
    },
    onError: () => query.invalidateQueries({ queryKey: ['boss-conversations'] }),
  })

  return (
    <section className="shrink-0 border-t border-line bg-surface px-4 py-3 md:px-6">
      <div className="rounded-xl border border-line-strong bg-input-bg p-2 focus-within:border-accent">
        {(stale || repeated) && (
          <div role="status" className="mb-1 flex flex-wrap items-center gap-2 px-1.5 text-[13px] text-[var(--status-warn)]">
            {stale ? (
              <>
                <span>有新消息，草稿仍保留。</span>
                <button className="font-medium text-accent hover:underline" disabled={blocked}
                  onClick={() => saveDraft({ text, version })}>已核对最新对话</button>
              </>
            ) : '与上一条已发消息相同，请勿重复发送。'}
          </div>
        )}
        <Textarea rows={2} aria-label="回复内容" value={text}
          placeholder="起草回复，复制后到 BOSS 直聘手动发送"
          className="block resize-none border-0 px-1.5 py-0.5 text-sm focus:border-transparent"
          onChange={(event) => edit(event.target.value)} />
        <div className="mt-1.5 flex items-center gap-2">
          <VoiceInput key={chat.id} disabled={!!review} onTranscript={(value) => edit(text + value)} />
          {!text && chat.suggested_reply && !duplicate(chat, chat.suggested_reply.trim()) && !onPlatformOnly(chat) && (
            <Button variant="ghost" size="xs" className="px-1 text-accent" onClick={() => edit(chat.suggested_reply)}>
              <Sparkles className="size-3.5" />使用建议
            </Button>
          )}
          <Button variant="primary" className="ml-auto" disabled={blocked || stale || repeated || !text.trim()}
            onClick={() => {
              copy.reset()
              setReview({ text: text.trim(), to: recipient(chat), version })
            }}>
            <Eye className="size-4" />预览回复
          </Button>
        </div>
      </div>
      {review && (
        <InboxDialog title="预览回复" busy={copy.isPending} onDismiss={() => setReview(null)}>
          <p className="break-words">收件人：<strong>{review.to}</strong></p>
          <Textarea readOnly ref={preview} aria-label="待复制的回复" rows={4} value={review.text}
            className="my-4 block max-h-[35vh] text-sm" />
          {changed || copy.error ? (
            <p role="alert" className="mb-3 text-[var(--status-warn)]">
              {copy.error?.message || '对话或同步状态已变化，请返回核对。'}
            </p>
          ) : (
            <div className="mb-4 space-y-1 text-[13px] leading-5 text-ink-secondary">
              {copy.data === 'copied' && <p role="status" className="font-medium text-[var(--status-ok)]">已复制，尚未发送。</p>}
              {copy.data === 'manual' && (
                <p role="alert" className="text-[var(--status-warn)]">无法写入剪贴板，请全选上方文字后手动复制。</p>
              )}
              <p>请在 BOSS 直聘选择对应会话，核对招聘人、岗位和最新消息后再粘贴发送。</p>
              <BossChatLink />
            </div>
          )}
          <div className="flex justify-end gap-2">
            <Button disabled={copy.isPending} onClick={() => setReview(null)}>继续编辑</Button>
            {copy.data === 'copied' ? (
              <Button variant="primary" onClick={() => setReview(null)}>完成</Button>
            ) : (
              <Button variant="primary" loading={copy.isPending} disabled={changed}
                onClick={() => copy.mutate(review)}>
                <Copy className="size-3.5" />确认并复制
              </Button>
            )}
          </div>
        </InboxDialog>
      )}
    </section>
  )
}
