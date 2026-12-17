import { create } from 'zustand'
import type { AgentBrowserState, CanvasTab, ThemeMode, WsEventMessage } from '@/types/api'

const INITIAL_BROWSER_CONTROL: AgentBrowserState = {
  status: 'idle',
  is_active: false,
  space_id: null,
  space_name: '',
  page_label: 'p1',
  current_site: '',
  current_url: '',
  current_action: '',
  tier: null,
  campaign_id: null,
  task_id: null,
  hitl_reason: null,
  started_at: null,
  updated_at: null,
  latest_screenshot_url: null,
  latest_screenshot_at: null,
  action_stream: [],
  can_pause: false,
  can_resume: false,
  can_handoff: false,
  can_stop: false,
}

export interface ToastItem {
  id: string
  level: 'info' | 'success' | 'warning' | 'error'
  title: string
  message?: string
  createdAt: number
}

function getInitialTheme(): ThemeMode {
  try {
    const saved = localStorage.getItem('autoresume-theme')
    if (saved === 'light' || saved === 'dark') return saved
  } catch {
    // ignore storage errors
  }
  return 'light'
}

function applyThemeToDom(theme: ThemeMode) {
  try {
    document.documentElement.setAttribute('data-theme', theme)
    localStorage.setItem('autoresume-theme', theme)
  } catch {
    // ignore
  }
}

interface WorkbenchState {
  theme: ThemeMode
  setTheme: (theme: ThemeMode) => void
  toggleTheme: () => void

  activeTab: CanvasTab
  setActiveTab: (tab: CanvasTab) => void
  assistantOpen: boolean
  setAssistantOpen: (open: boolean) => void
  selectedChatId: string | null
  setSelectedChatId: (id: string | null) => void

  settingsOpen: boolean
  setSettingsOpen: (open: boolean) => void

  wsStatus: 'connecting' | 'connected' | 'disconnected'
  setWsStatus: (status: 'connecting' | 'connected' | 'disconnected') => void

  browserControl: AgentBrowserState
  setBrowserControl: (state: AgentBrowserState) => void

  browserDrawerOpen: boolean
  setBrowserDrawerOpen: (open: boolean) => void

  events: WsEventMessage[]
  pushEvent: (event: WsEventMessage, showToast?: boolean) => void

  toasts: ToastItem[]
  pushToast: (toast: Omit<ToastItem, 'id' | 'createdAt'>) => void
  dismissToast: (id: string) => void
}

let seqCounter = 1

export const useWorkbenchStore = create<WorkbenchState>((set) => ({
  theme: getInitialTheme(),
  setTheme: (theme) => {
    applyThemeToDom(theme)
    set({ theme })
  },
  toggleTheme: () =>
    set((state) => {
      const next: ThemeMode = state.theme === 'dark' ? 'light' : 'dark'
      applyThemeToDom(next)
      return { theme: next }
    }),

  activeTab: 'home',
  setActiveTab: (activeTab) => set({ activeTab, assistantOpen: false }),
  assistantOpen: false,
  setAssistantOpen: (assistantOpen) => set({ assistantOpen }),
  selectedChatId: null,
  setSelectedChatId: (selectedChatId) => set({ selectedChatId }),

  settingsOpen: false,
  setSettingsOpen: (settingsOpen) => set({ settingsOpen }),

  wsStatus: 'connecting',
  setWsStatus: (wsStatus) => set({ wsStatus }),

  browserControl: INITIAL_BROWSER_CONTROL,
  setBrowserControl: (browserControl) =>
    set((state) => ({
      browserControl,
      browserDrawerOpen: browserControl.status === 'idle' ? false : state.browserDrawerOpen,
    })),

  browserDrawerOpen: false,
  setBrowserDrawerOpen: (browserDrawerOpen) => set({ browserDrawerOpen }),

  events: [],
  pushEvent: (event, showToast = true) =>
    set((state) => {
      const nextEvents = [event, ...state.events].slice(0, 80)
      const nextToasts = showToast
        ? [
            {
              id: `toast-${Date.now()}-${seqCounter++}`,
              level: event.level,
              title: event.title,
              message: event.message,
              createdAt: Date.now(),
            },
            ...state.toasts,
          ].slice(0, 3)
        : state.toasts
      return { events: nextEvents, toasts: nextToasts }
    }),

  toasts: [],
  pushToast: (toast) =>
    set((state) => ({
      toasts: [
        {
          ...toast,
          id: `toast-${Date.now()}-${seqCounter++}`,
          createdAt: Date.now(),
        },
        ...state.toasts,
      ].slice(0, 3),
    })),
  dismissToast: (id) =>
    set((state) => ({
      toasts: state.toasts.filter((t) => t.id !== id),
    })),
}))
