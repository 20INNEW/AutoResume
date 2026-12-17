import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Camera,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Hand,
  Loader2,
  Pause,
  Play,
  Square,
} from 'lucide-react'
import { api } from '@/api/client'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { Button, StatusDot, type DotTone } from '@/components/ui/primitives'
import { cn, parseIsoDate } from '@/lib/utils'
import type { BrowserActionLogItem, BrowserControlStatus } from '@/types/api'

function formatClock(iso?: string | null): string {
  const d = parseIsoDate(iso)
  if (!d) return '—'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

const STATUS_META: Record<
  BrowserControlStatus,
  { label: string; tone: DotTone; barBg: string }
> = {
  idle: { label: '空闲', tone: 'neutral', barBg: '' },
  controlling: {
    label: 'Ego Lite 操控中',
    tone: 'accent',
    barBg: 'bg-surface border-line-strong',
  },
  paused: {
    label: '操控已暂停',
    tone: 'warn',
    barBg: 'bg-surface border-[var(--status-warn)]/40',
  },
  handed_off: {
    label: '已移交人工接管',
    tone: 'warn',
    barBg: 'bg-surface border-[var(--status-warn)]/50',
  },
  stopping: {
    label: '正在停止',
    tone: 'neutral',
    barBg: 'bg-surface border-line',
  },
}

function actionStatusTone(status: BrowserActionLogItem['status']): DotTone {
  switch (status) {
    case 'running':
      return 'accent'
    case 'ok':
    case 'no_change':
      return 'ok'
    case 'paused':
    case 'handed_off':
      return 'warn'
    case 'error':
      return 'err'
    default:
      return 'neutral'
  }
}

export function AgentControlBar() {
  const queryClient = useQueryClient()
  const browserControl = useWorkbenchStore((s) => s.browserControl)
  const setBrowserControl = useWorkbenchStore((s) => s.setBrowserControl)
  const drawerOpen = useWorkbenchStore((s) => s.browserDrawerOpen)
  const setDrawerOpen = useWorkbenchStore((s) => s.setBrowserDrawerOpen)
  const pushToast = useWorkbenchStore((s) => s.pushToast)

  const autoCapturedRef = useRef(false)

  // Hydrate initial state on mount so page refresh mid-run restores the top bar immediately
  useEffect(() => {
    let active = true
    api
      .getBrowserControlState()
      .then((state) => {
        if (active) setBrowserControl(state)
      })
      .catch(() => {
        // ignore startup hydration error; WS will sync once connected
      })
    return () => {
      active = false
    }
  }, [setBrowserControl])

  // Escape collapses live drawer without affecting running agent
  useEffect(() => {
    if (!drawerOpen) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setDrawerOpen(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [drawerOpen, setDrawerOpen])

  const pauseMutation = useMutation({
    mutationFn: api.pauseBrowserControl,
    onSuccess: (res) => {
      setBrowserControl(res.state)
      pushToast({ level: 'info', title: '已暂停 Agent 操控' })
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '暂停失败', message: err.message }),
  })

  const resumeMutation = useMutation({
    mutationFn: () => api.resumeBrowserControl(false),
    onSuccess: (res) => {
      setBrowserControl(res.state)
      queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
      queryClient.invalidateQueries({ queryKey: ['chat-history'] })
      const title = res.state.status === 'idle'
        ? '已结束人工接管'
        : res.took_over_browser
          ? '已归还 Ego Lite 控制权'
          : 'Agent 已继续执行'
      pushToast({
        level: 'success',
        title,
      })
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '恢复失败', message: err.message }),
  })

  const handoffMutation = useMutation({
    mutationFn: api.handoffBrowserControl,
    onSuccess: (res) => {
      setBrowserControl(res.state)
      queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
      queryClient.invalidateQueries({ queryKey: ['chat-history'] })
      pushToast({ level: 'warning', title: '已移交 Ego Lite 给你接管' })
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '接管失败', message: err.message }),
  })

  const stopMutation = useMutation({
    mutationFn: api.stopBrowserControl,
    onSuccess: (res) => {
      setBrowserControl(res.state)
      queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
      queryClient.invalidateQueries({ queryKey: ['chat-history'] })
      pushToast({ level: 'info', title: '已停止 Agent 操控' })
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '停止失败', message: err.message }),
  })

  const screenshotMutation = useMutation({
    mutationFn: api.captureBrowserScreenshot,
    onSuccess: (res) => {
      setBrowserControl(res.state)
    },
  })

  // Auto-request one fresh screenshot when expanding drawer while agent-controlled (never during handed_off!)
  useEffect(() => {
    if (
      drawerOpen &&
      (browserControl.status === 'controlling' || browserControl.status === 'paused') &&
      !browserControl.latest_screenshot_url &&
      browserControl.space_id != null &&
      !autoCapturedRef.current &&
      !screenshotMutation.isPending
    ) {
      autoCapturedRef.current = true
      screenshotMutation.mutate()
    }
    if (browserControl.status === 'idle') {
      autoCapturedRef.current = false
    }
  }, [
    drawerOpen,
    browserControl.status,
    browserControl.latest_screenshot_url,
    browserControl.space_id,
    screenshotMutation,
  ])

  // Background reads release browser ownership between every two chats.
  // Keep the same-height rail (never stale controls) across those boundaries.
  const {data:sync} = useQuery({queryKey:['boss-sync-status'],queryFn:api.getBossSyncStatus, staleTime:5000})
  const permanent = sync?.sync_scope === 'all' && sync.auto_sync_enabled
  if (browserControl.status === 'idle') {
    return permanent ? <div role="region" aria-label="Agent 浏览器实时控制条"
      className="flex h-[76px] shrink-0 items-center gap-3 border-b border-line-strong bg-surface px-3 text-xs text-ink-secondary sm:h-11 sm:px-5">
      <StatusDot tone="neutral" /><span>Ego Lite 待命</span><span>·</span>
      <span>{sync.watch_status === 'watching' ? '正在监听 BOSS 会话' : 'BOSS 收件箱 · 等待下次巡检'}</span>
    </div> : null
  }

  const meta = STATUS_META[browserControl.status]
  const isControlling = browserControl.status === 'controlling'
  const isHandedOff = browserControl.status === 'handed_off'
  const anyControlBusy =
    pauseMutation.isPending ||
    resumeMutation.isPending ||
    handoffMutation.isPending ||
    stopMutation.isPending

  return (
    <div className="relative z-30 shrink-0">
      {/* Slim Global Real-Time Execution Bar */}
      <div
        role="region"
        aria-label="Agent 浏览器实时控制条"
        className={cn(
          'min-h-[40px] px-3 sm:px-5 py-1.5 border-b flex flex-wrap items-center justify-between gap-2 transition-colors',
          permanent && 'h-[76px] sm:h-11', meta.barBg
        )}
      >
        {/* Left: Clickable status + site + current action -> toggles live drawer */}
        <button
          type="button"
          onClick={() => setDrawerOpen(!drawerOpen)}
          aria-expanded={drawerOpen}
          className="w-full sm:flex-1 min-w-0 flex items-center gap-2.5 text-left group py-0.5 rounded-md"
        >
          <StatusDot tone={meta.tone} pulse={isControlling} />

          <span
            className={cn(
              'text-xs font-medium shrink-0',
              isControlling ? 'text-accent' : 'text-[var(--status-warn)]'
            )}
          >
            {meta.label}
          </span>

          {browserControl.current_site && (
            <>
              <span className="text-xs text-ink-muted shrink-0">·</span>
              <span className="text-xs font-medium text-ink max-w-[160px] truncate">
                {browserControl.current_site}
              </span>
            </>
          )}

          {browserControl.current_action && (
            <>
              <span className="text-xs text-ink-muted hidden sm:inline shrink-0">·</span>
              <span
                className="text-xs text-ink-secondary truncate min-w-0 hidden sm:inline"
                title={browserControl.current_action}
              >
                {browserControl.current_action}
              </span>
            </>
          )}

          {browserControl.tier && (
            <span className="hidden md:inline-flex items-center px-1.5 py-0.5 rounded border border-line bg-muted font-mono text-xs text-ink-muted shrink-0 leading-none">
              {browserControl.tier}
            </span>
          )}

          <span className="inline-flex items-center gap-1 text-xs text-ink-muted group-hover:text-ink transition-colors shrink-0 ml-1">
            <span>实况</span>
            {browserControl.action_stream.length > 0 && (
              <span className="font-mono tabular-nums">({browserControl.action_stream.length})</span>
            )}
            {drawerOpen ? (
              <ChevronUp className="w-3.5 h-3.5" />
            ) : (
              <ChevronDown className="w-3.5 h-3.5" />
            )}
          </span>
        </button>

        {/* Right: One-click Pause / Resume / Take Over (handOff) / Stop */}
        <div
          className="flex items-center gap-1.5 shrink-0"
          onClick={(e) => e.stopPropagation()}
        >
          {browserControl.can_pause && (
            <Button
              variant="secondary"
              size="xs"
              loading={pauseMutation.isPending}
              disabled={anyControlBusy && !pauseMutation.isPending}
              onClick={() => pauseMutation.mutate()}
              title="暂停 Agent 操控"
            >
              <Pause className="w-3 h-3" />
              <span>暂停浏览器</span>
            </Button>
          )}

          {browserControl.can_resume && (
            <Button
              variant="primary"
              size="xs"
              loading={resumeMutation.isPending}
              disabled={anyControlBusy && !resumeMutation.isPending}
              onClick={() => resumeMutation.mutate()}
              title={isHandedOff ? '通过 takeOverTaskSpace 归还 Agent 继续' : '继续执行'}
            >
              <Play className="w-3 h-3" />
              <span>{isHandedOff ? '归还 Agent' : '继续'}</span>
            </Button>
          )}

          {browserControl.can_handoff && (
            <Button
              variant="secondary"
              size="xs"
              loading={handoffMutation.isPending}
              disabled={anyControlBusy && !handoffMutation.isPending}
              onClick={() => handoffMutation.mutate()}
              title="移交整个浏览器，不是单条会话"
            >
              <Hand className="w-3 h-3" />
              <span>接管浏览器</span>
            </Button>
          )}

          {browserControl.can_stop && (
            <Button
              variant="danger"
              size="xs"
              loading={stopMutation.isPending}
              disabled={anyControlBusy && !stopMutation.isPending}
              onClick={() => stopMutation.mutate()}
              title="立即停止当前 Agent 浏览器操控"
            >
              <Square className="w-3 h-3" />
              <span>停止操控</span>
            </Button>
          )}
        </div>
      </div>

      {/* Expandable Live Drawer: Action Stream + Latest Screenshot */}
      {drawerOpen && (
        <div
          style={{ boxShadow: 'var(--shadow-float)' }}
          className="absolute inset-x-0 max-h-[60dvh] overflow-auto border-b border-line bg-pane px-4 sm:px-5 py-4"
        >
          <div className="max-w-6xl mx-auto grid grid-cols-1 lg:grid-cols-12 gap-4">
            {/* Left: Real-time Action Stream */}
            <div className="lg:col-span-7 flex flex-col min-w-0 rounded-xl border border-line bg-surface overflow-hidden">
              <div className="px-3.5 py-2 border-b border-line flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-ink">实时动作流</span>
                <div className="flex items-center gap-2 text-xs text-ink-muted font-mono tabular-nums">
                  {browserControl.space_id != null && <span>Space #{browserControl.space_id}</span>}
                  {browserControl.started_at && (
                    <span>始于 {formatClock(browserControl.started_at)}</span>
                  )}
                </div>
              </div>

              <div className="max-h-60 overflow-y-auto divide-y divide-line">
                {browserControl.action_stream.length === 0 ? (
                  <p className="px-4 py-8 text-center text-xs text-ink-muted">暂无执行动作记录</p>
                ) : (
                  browserControl.action_stream.map((item) => (
                    <div
                      key={item.id}
                      className="px-3.5 py-2.5 flex items-start justify-between gap-3 text-xs"
                    >
                      <div className="flex items-start gap-2.5 min-w-0">
                        <div className="pt-1 shrink-0">
                          {item.status === 'running' ? (
                            <Loader2 className="w-3 h-3 animate-spin text-accent" />
                          ) : (
                            <StatusDot tone={actionStatusTone(item.status)} />
                          )}
                        </div>
                        <div className="min-w-0 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            {item.site && (
                              <span className="font-medium text-ink shrink-0">{item.site}</span>
                            )}
                            <span className="text-ink-secondary break-words">{item.action}</span>
                          </div>
                          {item.detail && item.detail !== item.action && (
                            <p className="text-xs text-ink-muted break-words">{item.detail}</p>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-2 shrink-0 font-mono text-xs text-ink-muted tabular-nums">
                        {item.tier && <span>{item.tier}</span>}
                        {item.duration_ms != null && (
                          <span>
                            {item.duration_ms >= 1000
                              ? `${(item.duration_ms / 1000).toFixed(1)}s`
                              : `${item.duration_ms}ms`}
                          </span>
                        )}
                        <span>{formatClock(item.timestamp)}</span>
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>

            {/* Right: Latest Page Screenshot */}
            <div className="lg:col-span-5 flex flex-col min-w-0 rounded-xl border border-line bg-surface overflow-hidden">
              <div className="px-3.5 py-2 border-b border-line flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <span className="text-xs font-medium text-ink shrink-0">最新页面画面</span>
                  {browserControl.latest_screenshot_at && (
                    <span className="font-mono text-xs text-ink-muted tabular-nums shrink-0">
                      {formatClock(browserControl.latest_screenshot_at)}
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-1.5 shrink-0">
                  {browserControl.current_url && /^https?:\/\//i.test(browserControl.current_url) && (
                    <a
                      href={browserControl.current_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 px-2 h-6 rounded text-xs text-ink-secondary hover:text-ink hover:bg-muted transition-colors"
                      title={browserControl.current_url}
                    >
                      <span>页面</span>
                      <ExternalLink className="w-3 h-3" />
                    </a>
                  )}
                  <Button
                    variant="ghost"
                    size="xs"
                    className="h-6 px-2"
                    loading={screenshotMutation.isPending}
                    disabled={browserControl.space_id == null || isHandedOff}
                    title={isHandedOff ? '人工接管期间不主动截屏，避免打断 Ego Lite 操作' : '刷新最新页面画面'}
                    onClick={() => screenshotMutation.mutate()}
                  >
                    {!screenshotMutation.isPending && <Camera className="w-3 h-3" />}
                    <span>刷新</span>
                  </Button>
                </div>
              </div>

              <div className="flex-1 min-h-[168px] max-h-60 bg-canvas/60 flex items-center justify-center p-2 overflow-hidden">
                {browserControl.latest_screenshot_url ? (
                  <a
                    href={browserControl.latest_screenshot_url}
                    target="_blank"
                    rel="noreferrer"
                    className="block w-full h-full flex items-center justify-center"
                    title="点击查看原图"
                  >
                    <img
                      src={browserControl.latest_screenshot_url}
                      alt={`${browserControl.current_site || 'Ego Lite'} 实时页面截图`}
                      className="max-h-56 w-auto max-w-full rounded-md border border-line object-contain"
                    />
                  </a>
                ) : (
                  <p className="text-xs text-ink-muted text-center px-4">
                    {screenshotMutation.isPending
                      ? '正在截取当前页面...'
                      : isHandedOff
                        ? '人工接管中，请在 Ego Lite 完成操作后点击「归还 Agent」'
                        : '等待页面截图'}
                  </p>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
