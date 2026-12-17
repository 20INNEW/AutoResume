import React, { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, ArrowUp, Loader2, Paperclip, Plus, Sparkles, Upload, X } from 'lucide-react'
import { api } from '@/api/client'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { Button } from '@/components/ui/primitives'
import { VoiceInput } from '@/components/chat/VoiceInput'
import { CampaignPlanCard } from '@/components/chat/CampaignPlanCard'
import { CuTaskCard } from '@/components/chat/CuTaskCard'
import { HitlRequestCard } from '@/components/chat/HitlRequestCard'
import { cn } from '@/lib/utils'

function renderInlineMarkdown(line: string, keyPrefix: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = []
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)\s]+\))/g
  let lastIdx = 0
  let match: RegExpExecArray | null
  let part = 0

  while ((match = tokenRe.exec(line)) !== null) {
    if (match.index > lastIdx) {
      nodes.push(line.slice(lastIdx, match.index))
    }
    const token = match[0]
    if (token.startsWith('**') && token.endsWith('**')) {
      nodes.push(
        <strong key={`${keyPrefix}-b-${part++}`} className="font-semibold text-ink">
          {token.slice(2, -2)}
        </strong>
      )
    } else if (token.startsWith('`') && token.endsWith('`')) {
      nodes.push(
        <code
          key={`${keyPrefix}-c-${part++}`}
          className="font-mono text-xs px-1 py-0.5 rounded bg-muted text-ink"
        >
          {token.slice(1, -1)}
        </code>
      )
    } else if (token.startsWith('[')) {
      const linkMatch = /^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/.exec(token)
      if (linkMatch) {
        nodes.push(
          <a
            key={`${keyPrefix}-a-${part++}`}
            href={linkMatch[2]}
            target="_blank"
            rel="noreferrer"
            className="text-accent hover:underline underline-offset-2"
          >
            {linkMatch[1]}
          </a>
        )
      } else {
        nodes.push(token)
      }
    }
    lastIdx = match.index + token.length
  }

  if (lastIdx < line.length) {
    nodes.push(line.slice(lastIdx))
  }
  return nodes
}

function renderAssistantContent(content: string): React.ReactNode {
  const lines = content.replace(/\r\n/g, '\n').split('\n')
  const blocks: React.ReactNode[] = []
  let i = 0
  let blockIdx = 0

  while (i < lines.length) {
    const rawLine = lines[i]
    const trimmed = rawLine.trim()

    if (!trimmed) {
      i += 1
      continue
    }

    // Fenced code block
    if (trimmed.startsWith('```')) {
      const codeLines: string[] = []
      i += 1
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i])
        i += 1
      }
      if (i < lines.length) i += 1
      blocks.push(
        <pre
          key={`code-${blockIdx++}`}
          className="rounded-lg border border-line bg-canvas px-3 py-2 font-mono text-xs text-ink overflow-x-auto leading-relaxed"
        >
          <code>{codeLines.join('\n')}</code>
        </pre>
      )
      continue
    }

    // Heading (#, ##, ###)
    const headingMatch = /^(#{1,3})\s+(.+)$/.exec(trimmed)
    if (headingMatch) {
      const level = headingMatch[1].length
      const text = headingMatch[2]
      blocks.push(
        <p
          key={`h-${blockIdx++}`}
          className={cn(
            'font-semibold text-ink tracking-[-0.01em] pt-0.5',
            level === 1 ? 'text-[14.5px]' : 'text-[13.5px]'
          )}
        >
          {renderInlineMarkdown(text, `h-${blockIdx}`)}
        </p>
      )
      i += 1
      continue
    }

    // Unordered list
    if (/^[-*•]\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ''))
        i += 1
      }
      const listKey = `ul-${blockIdx++}`
      blocks.push(
        <ul key={listKey} className="space-y-1 pl-4 list-disc marker:text-ink-muted">
          {items.map((item, idx) => (
            <li key={`${listKey}-${idx}`} className="leading-[1.68]">
              {renderInlineMarkdown(item, `${listKey}-${idx}`)}
            </li>
          ))}
        </ul>
      )
      continue
    }

    // Ordered list
    if (/^\d+[.)]\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^\d+[.)]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+[.)]\s+/, ''))
        i += 1
      }
      const listKey = `ol-${blockIdx++}`
      blocks.push(
        <ol key={listKey} className="space-y-1 pl-4 list-decimal marker:text-ink-muted marker:font-mono">
          {items.map((item, idx) => (
            <li key={`${listKey}-${idx}`} className="leading-[1.68]">
              {renderInlineMarkdown(item, `${listKey}-${idx}`)}
            </li>
          ))}
        </ol>
      )
      continue
    }

    // Regular paragraph (merge consecutive plain lines until blank/block syntax)
    const paraLines: string[] = []
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith('```') &&
      !/^#{1,3}\s+/.test(lines[i].trim()) &&
      !/^[-*•]\s+/.test(lines[i].trim()) &&
      !/^\d+[.)]\s+/.test(lines[i].trim())
    ) {
      paraLines.push(lines[i])
      i += 1
    }
    const pKey = `p-${blockIdx++}`
    blocks.push(
      <p key={pKey} className="leading-[1.72]">
        {paraLines.map((line, idx) => (
          <React.Fragment key={`${pKey}-${idx}`}>
            {renderInlineMarkdown(line, `${pKey}-${idx}`)}
            {idx < paraLines.length - 1 && <br />}
          </React.Fragment>
        ))}
      </p>
    )
  }

  return <div className="space-y-2">{blocks}</div>
}

export function ChatPane() {
  const queryClient = useQueryClient()
  const open = useWorkbenchStore((s) => s.assistantOpen)
  const setOpen = useWorkbenchStore((s) => s.setAssistantOpen)
  const setActiveTab = useWorkbenchStore((s) => s.setActiveTab)
  const setSettingsOpen = useWorkbenchStore((s) => s.setSettingsOpen)

  const [input, setInput] = useState('')
  const [dragging, setDragging] = useState(false)
  const [confirmReset, setConfirmReset] = useState(false)
  const [problem, setProblem] = useState('')
  const listRef = useRef<HTMLDivElement>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  const history = useQuery({
    queryKey: ['chat-history'], queryFn: api.getChatHistory,
    enabled: open, refetchInterval: open ? 12_000 : false,
  })
  const plan = useQuery({
    queryKey: ['active-campaign'], queryFn: api.getActiveCampaign, enabled: open,
  })
  const health = useQuery({ queryKey: ['health'], queryFn: api.getHealth, enabled: open })
  const messages = history.data?.messages ?? []
  const current = plan.data === undefined ? history.data?.active_campaign ?? null : plan.data
  const locked = current?.authorized || current?.status === 'running'
  const hasResume = history.data?.has_resume
  const keyMissing = (health.data?.deepseek_configured ?? history.data?.deepseek_configured) === false
  const readError = history.error || plan.error
  const roles = current?.strategy.target_roles ?? []

  useEffect(() => {
    if (!open) {
      setConfirmReset(false)
      setDragging(false)
      return
    }
    const frame = requestAnimationFrame(() => {
      const list = listRef.current
      if (list) list.scrollTop = list.scrollHeight
    })
    return () => cancelAnimationFrame(frame)
  }, [messages.length, open])

  useEffect(() => {
    if (!open) return
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, 148) + 'px'
  }, [input, open])

  async function refresh(...keys: string[]) {
    await Promise.all(['chat-history', 'active-campaign', ...keys].map((key) =>
      queryClient.invalidateQueries({ queryKey: [key] })
    ))
  }

  const upload = useMutation({
    mutationFn: async (file: File) => {
      const resume = await api.uploadResume(file)
      if (!resume.id) throw new Error('未收到简历编号，请在简历页核对。')
      return resume.title
    },
    onSuccess: () => refresh('resumes', 'market-insights', 'health', 'analytics', 'llm-usage'),
    onError: (err: Error) => setProblem('上传失败：' + err.message),
  })

  const send = useMutation({
    mutationFn: (text: string) => api.sendChatMessage(text.trim()),
    onSuccess: async (_, sent) => {
      setInput((draft) => draft === sent ? '' : draft)
      await refresh('market-insights', 'campaign-queue', 'health', 'analytics', 'llm-usage', 'boss-sync-status')
    },
    onError: (err: Error) => setProblem('发送失败：' + err.message),
  })

  const reset = useMutation({
    mutationFn: async () => {
      const result = await api.resetChat()
      if (!result.reset) throw new Error('新对话未建立，请稍后重试。')
    },
    onSuccess: () => {
      setConfirmReset(false)
      return refresh()
    },
    onError: (err: Error) => setProblem('重置失败：' + err.message),
  })

  const busy = upload.isPending || send.isPending || reset.isPending
  const blocked = busy || !!readError || !history.data || plan.isPending
  const canUpload = !blocked && !locked
  const canSend = !blocked && !!input.trim()
  function submit() {
    if (!canSend) return
    setProblem('')
    setConfirmReset(false)
    upload.reset()
    send.mutate(input)
  }

  function selectFile(file?: File) {
    if (!file || !canUpload) return
    setConfirmReset(false)
    setProblem('')
    if (!/\.(pdf|docx?|txt|md)$/i.test(file.name)) {
      setProblem('请选择 PDF、Word、TXT 或 Markdown 简历。')
      return
    }
    upload.mutate(file)
  }

  function appendText(text: string) {
    setInput((draft) => draft ? draft + ' ' + text : text)
    textareaRef.current?.focus()
  }

  return (
    <section
      className="relative flex h-full min-h-0 flex-col border-l border-line bg-surface text-ink"
      onDragOver={(e) => {
        e.preventDefault()
        if (canUpload && e.dataTransfer.types.includes('Files')) setDragging(true)
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false)
      }}
      onDrop={(e) => {
        e.preventDefault()
        setDragging(false)
        selectFile(e.dataTransfer.files[0])
      }}
    >
      {dragging && (
        <div className="pointer-events-none absolute inset-3 z-30 flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-accent bg-surface">
          <Upload size={24} className="text-accent" />
          <p className="text-sm font-medium">松开上传简历</p>
        </div>
      )}
      <header className="flex h-16 shrink-0 items-center justify-between gap-2 border-b border-line px-4">
        <h2 className="flex items-center gap-2 font-semibold">
          <Sparkles size={18} className="text-accent" /> 求职助手
        </h2>
        <div className="flex items-center gap-1">
          {messages.length > 0 && !locked && (
            <Button variant="ghost" disabled={blocked} onClick={() => setConfirmReset(!confirmReset)}>
              <Plus size={15} /> 新对话
            </Button>
          )}
          <Button variant="ghost" aria-label="关闭求职助手" className="w-8 px-0" onClick={() => setOpen(false)}>
            <X size={18} />
          </Button>
        </div>
      </header>

      {confirmReset && !locked && (
        <div className="space-y-2 border-b border-line bg-pane px-5 py-3 text-sm" role="alert">
          <p>要清空助手历史并开启新对话吗？</p>
          <div className="flex gap-2">
            <Button disabled={busy} onClick={() => setConfirmReset(false)}>取消</Button>
            <Button variant="danger" disabled={blocked} onClick={() => { setProblem(''); reset.mutate() }}>
              清空并新建
            </Button>
          </div>
        </div>
      )}

      <div ref={listRef} className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain px-5 py-6 text-sm [overflow-wrap:anywhere]">
        {history.isPending && <p className="text-ink-muted">正在读取对话…</p>}
        {keyMissing && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-muted px-3.5 py-3">
            <p className="text-[13px] text-ink-secondary">使用 DeepSeek 需要先配置密钥。</p>
            <button className="text-[13px] font-semibold text-accent" onClick={() => { setOpen(false); setSettingsOpen(true) }}>
              去设置
            </button>
          </div>
        )}

        {history.data && messages.length === 0 && (
          <div className="space-y-4 leading-6">
            {locked ? (
              <>
                <h3 className="text-lg font-semibold">想了解哪些岗位的进展？</h3>
                <p className="text-ink-secondary">本轮投递方案已锁定。要调整方案，请先在工作台停止本轮任务。</p>
              </>
            ) : (
              <>
                <h3 className="text-lg font-semibold">{hasResume ? '这次想找什么样的工作？' : '从一份简历开始'}</h3>
                {!hasResume && (
                  <>
                    <p className="text-ink-secondary">上传简历后，我会根据你的经历推荐岗位方向。也可以先聊聊求职偏好。</p>
                    <Button variant="primary" size="md" disabled={!canUpload} onClick={() => fileRef.current?.click()}>
                      <Upload size={15} /> 选择简历
                    </Button>
                  </>
                )}
                {roles.length > 0 && (
                  <p>草稿里的方向是 <strong className="font-semibold">{roles.join('、')}</strong>，还想调整吗？</p>
                )}
                <ol className="space-y-3 border-l-2 border-accent pl-4 text-ink-secondary">
                  <li>想去哪些城市？{roles.length ? '' : '想做什么岗位？'}找实习、校招还是社招？</li>
                  <li>期望的日薪或月薪是多少？接受面议吗？</li>
                  <li>只看今天活跃的 HR 吗？每天最多联系几位，还是尽量用满额度？</li>
                  <li>是否托管普通问答？招呼后主动发附件和 HR 索要时发送，可分别在方案中授权。</li>
                </ol>
                <p>可以分几次说，我会整理成一份待确认的方案。</p>
              </>
            )}
          </div>
        )}

        {messages.map((msg) => msg.role === 'user' ? (
          <div key={msg.id} className="flex justify-end">
            <div className="max-w-[88%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-[var(--bg-bubble-user)] px-3.5 py-2.5 leading-relaxed">
              {msg.content}
            </div>
          </div>
        ) : (
          <div key={msg.id} className="max-w-full">
            {msg.content.trim() && renderAssistantContent(msg.content)}
            {msg.card_payload && (
              <>
                {(msg.card_type === 'campaign_plan' || msg.card_type === 'campaign_status') && (
                  <CampaignPlanCard payload={msg.card_payload} activeCampaign={current} />
                )}
                {msg.card_type === 'hitl_request' && <HitlRequestCard payload={msg.card_payload} />}
                {msg.card_type === 'cu_task' && <CuTaskCard payload={msg.card_payload} />}
              </>
            )}
          </div>
        ))}
      </div>

      <div className="shrink-0 space-y-2.5 px-4 pb-4 pt-2">
        {readError ? (
          <div role="alert" className="flex items-center justify-between gap-2 text-[13px] text-[var(--status-err)]">
            <p className="max-h-20 overflow-y-auto break-words">读取失败：{readError.message}</p>
            <Button size="xs" onClick={() => refresh()}>重试</Button>
          </div>
        ) : problem ? (
          <p role="alert" className="max-h-20 overflow-y-auto break-words text-[13px] text-[var(--status-err)]">{problem}</p>
        ) : busy ? (
          <p role="status" className="flex items-center gap-2 text-[13px] text-ink-secondary">
            <Loader2 size={15} className="animate-spin text-accent" />
            {upload.isPending ? '正在上传和分析简历…' : reset.isPending ? '正在开启新对话…' : '正在处理你的消息…'}
          </p>
        ) : history.data && (
          <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
            {upload.isSuccess && (
              <button className="flex w-full items-center gap-2 text-left" onClick={() => setActiveTab('resume')}>
                <span className="truncate text-ink-secondary">已上传：{upload.data}</span>
                <span className="ml-auto shrink-0 text-accent">查看简历</span>
              </button>
            )}
            <p className="min-w-0 flex-1 text-ink-secondary">
              {locked ? '本轮方案已锁定' : current?.missing_fields.length
                ? <span className="line-clamp-2" title={current.missing_fields.join('、')}>待核对：{current.missing_fields.join('、')}</span>
                : '正式投递前会请你确认'}
            </p>
            <button
              className="inline-flex shrink-0 items-center gap-1 font-medium text-accent hover:underline"
              onClick={() => setActiveTab(locked ? 'home' : hasResume ? 'boss_apply' : 'resume')}
            >
              {locked ? '查看工作台' : hasResume ? '核对投递方案' : '管理简历'} <ArrowRight size={14} />
            </button>
          </div>
        )}
        <div className="rounded-xl border border-line-strong bg-input-bg focus-within:border-accent">
          <textarea
            ref={textareaRef}
            aria-label="给求职助手的消息"
            placeholder={locked ? '给助手发消息…' : '告诉我你的求职偏好…'}
            rows={1}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                e.preventDefault()
                submit()
              }
            }}
            className="block max-h-[25dvh] w-full resize-none bg-transparent px-3.5 pb-1.5 pt-3 text-sm leading-6 placeholder:text-ink-muted focus:outline-none"
          />
          <div className="flex items-center justify-between gap-2 px-2.5 pb-2.5 pt-1">
            <div className="flex items-center gap-1">
              <input
                ref={fileRef} type="file" accept=".pdf,.docx,.doc,.txt,.md" hidden
                onChange={(e) => {
                  selectFile(e.target.files?.[0])
                  e.target.value = ''
                }}
              />
              <Button
                variant="ghost" aria-label="上传简历" className="w-8 px-0"
                disabled={!canUpload} title={locked ? '先停止本轮任务，再更换简历' : '上传简历'}
                onClick={() => fileRef.current?.click()}
              >
                <Paperclip size={16} />
              </Button>
              {open && <VoiceInput onTranscript={appendText} disabled={busy} />}
            </div>
            <Button
              variant="primary" aria-label="发送消息" title="发送给助手" className="w-8 px-0"
              disabled={!canSend} onClick={submit}
            >
              <ArrowUp size={17} />
            </Button>
          </div>
        </div>
      </div>
    </section>
  )
}
