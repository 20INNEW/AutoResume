import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ChartNoAxesCombined, FileUser, LayoutDashboard, ListChecks, MessagesSquare,
  ListFilter, Moon, Settings2, SlidersHorizontal, Sparkles, Sun, type LucideIcon,
} from 'lucide-react'
import { api } from '@/api/client'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { ChatPane } from '@/components/chat/ChatPane'
import { AgentControlBar } from './AgentControlBar'
import { SettingsDrawer } from './SettingsDrawer'
import { PickNotices, showReview } from '@/views/ReviewView'
import { needsHandoff } from '@/lib/boss'
import { cn } from '@/lib/utils'
import type { CanvasTab } from '@/types/api'

const tabs: Array<[CanvasTab, string, LucideIcon]> = [
  ['home', '工作台', LayoutDashboard], ['resume', '简历', FileUser],
  ['boss_apply', '投递方案', SlidersHorizontal], ['review', '待评估', ListFilter], ['progress', '岗位进度', ListChecks],
  ['boss', '会话', MessagesSquare], ['analytics', '统计', ChartNoAxesCombined],
]

function AssistantDrawer() {
  const open = useWorkbenchStore(s => s.assistantOpen)
  const setOpen = useWorkbenchStore(s => s.setAssistantOpen)
  const dialog = useRef<HTMLDialogElement>(null)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    if (open) {
      setLoaded(true)
      dialog.current?.showModal()
    } else dialog.current?.close()
  }, [open])
  return (
    <dialog ref={dialog} aria-label="求职助手" onCancel={() => setOpen(false)}
      onClick={e => { if (e.target === e.currentTarget) setOpen(false) }}
      className="m-0 ml-auto w-full max-w-[440px] h-dvh max-h-full p-0 bg-pane text-ink backdrop:bg-black/30">
      {loaded && <div className="h-full"><ChatPane /></div>}
    </dialog>
  )
}

export function WorkbenchLayout({ children }: { children: ReactNode }) {
  const active = useWorkbenchStore(s => s.activeTab)
  const go = useWorkbenchStore(s => s.setActiveTab)
  const theme = useWorkbenchStore(s => s.theme)
  const toggleTheme = useWorkbenchStore(s => s.toggleTheme)
  const settings = useWorkbenchStore(s => s.setSettingsOpen)
  const assistant = useWorkbenchStore(s => s.setAssistantOpen)
  // Passive reads only. Opening the workbench never starts a scan or a task.
  const chats = useQuery({
    queryKey: ['boss-conversations'], queryFn: () => api.listBossConversations(),
    refetchInterval: active === 'boss' ? false : 25_000,
  })
  const attention = chats.isError ? 0 : chats.data?.filter(needsHandoff).length ?? 0
  const themeLabel = theme === 'dark' ? '切换浅色' : '切换深色'
  return (
    <div className="h-dvh flex flex-col overflow-hidden bg-canvas text-ink">
      <header className="shrink-0 bg-surface border-b border-line">
        <div className="mx-auto max-w-[1550px] px-4 lg:px-8 flex flex-wrap justify-between items-center gap-x-3">
          <button onClick={() => go('home')} className="h-14 lg:h-16 flex gap-2.5 items-center">
            <svg viewBox="0 0 36 36" width="32" height="32" aria-hidden="true">
              <rect width="36" height="36" rx="10" fill="#554bd9"/>
              <path fill="#fff" d="M6 25.6 16.3 8.1a2 2 0 0 1 3.4 0l3.1 5.3-7.4 12.2Z"/>
              <path fill="#B9CBFF" d="m18.5 25.6 5.9-9.7 5.7 9.7Z"/>
            </svg>
            <span className="text-[19px] font-bold tracking-[-.045em]">AutoResume</span>
          </button>
          <nav aria-label="主导航" className="order-last w-full lg:order-none lg:w-auto flex justify-between gap-2 overflow-x-auto lg:gap-3 xl:gap-5">
            {tabs.map(([id, label, Icon]) => (
              <button key={id} aria-current={active === id ? 'page' : undefined} onClick={() => id === 'review' ? showReview('pending') : go(id)}
                className={cn('h-10 lg:h-16 flex items-center gap-1 lg:gap-1.5 relative text-xs sm:text-sm font-medium whitespace-nowrap transition-colors hover:text-accent',
                  active === id ? 'text-accent after:absolute after:inset-x-0 after:bottom-0 after:h-[3px] after:bg-accent after:rounded-t' : 'text-ink-secondary')}>
                <Icon size={16} className="hidden sm:block"/>{label}
                {id === 'boss' && attention > 0 &&
                  <span className="text-[11px] min-w-4 rounded-md bg-[var(--status-warn)] px-1 leading-4 text-white tabular-nums">{attention}</span>}
              </button>
            ))}
          </nav>
          <div className="flex items-center gap-0.5 sm:gap-2">
            <PickNotices/>
            <button onClick={() => assistant(true)} aria-label="打开求职助手"
              className="flex items-center gap-1.5 h-8 px-2.5 sm:px-3 rounded-lg text-accent bg-accent-soft text-[13px] font-semibold hover:brightness-95">
              <Sparkles size={15}/><span className="hidden sm:inline">求职助手</span>
            </button>
            <button title={themeLabel} aria-label={themeLabel} onClick={toggleTheme} className="p-2 text-ink-secondary rounded-md hover:bg-muted">
              {theme === 'dark' ? <Sun size={17}/> : <Moon size={17}/>}
            </button>
            <button aria-label="打开设置" title="设置" onClick={() => settings(true)} className="p-2 text-ink-secondary rounded-md hover:bg-muted">
              <Settings2 size={18}/>
            </button>
          </div>
        </div>
      </header>
      <AgentControlBar/>
      <main key={active} className="flex-1 min-h-0 overflow-y-auto">{children}</main>
      <AssistantDrawer/>
      <SettingsDrawer/>
    </div>
  )
}
