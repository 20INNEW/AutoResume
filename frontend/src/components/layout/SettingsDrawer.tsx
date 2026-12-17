import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, Save, X } from 'lucide-react'
import { api } from '@/api/client'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { Button, Input, Select, StatusDot, Switch } from '@/components/ui/primitives'
import type { AppSettings } from '@/types/api'

const MODELS = ['deepseek-flash', 'deepseek-v4-pro']
const BUDGET = [
  { key: 'daily_budget_rmb', label: '每日上限（元）', min: 0, max: 1e12, step: 'any' },
  { key: 'per_task_budget_rmb', label: '单任务上限（元）', min: 0, max: 1e12, step: 'any' },
] as const
const CHECKS = [
  { key: 'boss_scan_interval_minutes', label: '巡检间隔（分钟）', min: 1, max: 240, step: 1 },
  { key: 'boss_max_auto_turns_per_chat', label: '每条会话最多回复（轮）', min: 1, max: 20, step: 1 },
] as const

export function SettingsDrawer() {
  const open = useWorkbenchStore((s) => s.settingsOpen)
  // Discard every unsaved field on cancel, outside click and Escape.
  return open ? <SettingsPanel /> : null
}

function SettingsPanel() {
  const queryClient = useQueryClient()
  const setOpen = useWorkbenchStore((s) => s.setSettingsOpen)
  const setActiveTab = useWorkbenchStore((s) => s.setActiveTab)
  const pushToast = useWorkbenchStore((s) => s.pushToast)
  const dialog = useRef<HTMLDialogElement>(null)
  const [editingKey, setEditingKey] = useState(false)
  const [changes, setChanges] = useState<Partial<AppSettings>>({})
  const [showError, setShowError] = useState(false)
  const health = useQuery({ queryKey: ['health'], queryFn: api.getHealth })
  const { data: settings, error, refetch } = useQuery({ queryKey: ['settings'], queryFn: api.getSettings })

  useEffect(() => {
    const panel = dialog.current!
    panel.showModal()
    return () => panel.close()
  }, [])

  // Track edited fields, not a copy of credentials and unrelated permissions.
  function change<K extends keyof AppSettings>(key: K, value: AppSettings[K]) {
    setChanges((prev) => {
      const next = { ...prev }
      if (value === settings?.[key] || value === undefined) delete next[key]
      else next[key] = value
      return next
    })
    setShowError(false)
  }

  const save = useMutation({
    mutationFn: async () => {
      const updated = await api.updateSettings(changes)
      for (const key of Object.keys(changes) as (keyof AppSettings)[]) {
        const loaded = key === 'deepseek_api_key'
          ? updated.deepseek_api_key_set
          : updated[key] === changes[key]
        if (!loaded) throw new Error('重新读取的配置与保存内容不一致，请核对后重试。')
      }
      return updated
    },
    gcTime: 0,
    onSuccess: (updated) => {
      queryClient.setQueryData(['settings'], updated)
      for (const key of ['boss-sync-status', 'health', 'chat-history', 'analytics']) {
        queryClient.invalidateQueries({ queryKey: [key] })
      }
      pushToast({ level: 'success', title: '设置已保存' })
      setOpen(false)
    },
    onError: () => {
      setShowError(true)
      queryClient.invalidateQueries({ queryKey: ['settings'] })
    },
  })
  const keyConfigured = settings?.deepseek_api_key_set || health.data?.deepseek_configured
  const browserReady = health.data?.ego_browser_available && !health.isError
  const model = changes.deepseek_primary_model ?? settings?.deepseek_primary_model
  const dirty = Object.keys(changes).length > 0

  function numericFields(fields: typeof CHECKS | typeof BUDGET) {
    return (
      <div className="grid grid-cols-2 gap-3">
        {fields.map((field) => (
          <label key={field.key} className="flex min-w-0 flex-col justify-between gap-1.5 text-[13px] text-ink-secondary">
            {field.label}
            <Input
              className="h-9 text-sm text-ink tabular-nums"
              type="number"
              min={field.min}
              max={field.key === 'boss_max_auto_turns_per_chat' ? settings?.boss_max_auto_turns_per_chat : field.max}
              step={field.step}
              required
              defaultValue={settings?.[field.key]}
              onChange={(e) => change(field.key, e.target.valueAsNumber)}
            />
          </label>
        ))}
      </div>
    )
  }

  return (
    <dialog
      ref={dialog}
      aria-label="设置"
      className="m-0 ml-auto h-[100dvh] max-h-none w-[440px] max-w-full border-l border-line bg-surface p-0 text-ink shadow-xl backdrop:bg-black/35"
      onClick={(e) => {
        if (e.target === dialog.current && !save.isPending) setOpen(false)
      }}
      onCancel={(e) => {
        e.preventDefault()
        if (!save.isPending) setOpen(false)
      }}
    >
      <form
        className="flex h-full flex-col"
        onSubmit={(e) => {
          e.preventDefault()
          if (settings && !error && dirty && !save.isPending) save.mutate()
        }}
      >
        <header className="flex h-16 shrink-0 items-center justify-between border-b border-line px-5">
          <h2 className="font-semibold">设置</h2>
          <Button type="button" variant="ghost" aria-label="关闭设置" className="w-8 px-0" disabled={save.isPending} onClick={() => setOpen(false)}>
            <X size={18} />
          </Button>
        </header>

        <div className="min-h-0 flex-1 divide-y divide-line overflow-y-auto text-sm">
          {error && (
            <div role="alert" className="space-y-2 p-5 text-[var(--status-err)]">
              <p>读取设置失败：{error.message}</p>
              <Button type="button" onClick={() => refetch()}>重新读取</Button>
            </div>
          )}
          {!settings && !error && <p className="p-5 text-ink-muted">正在读取设置…</p>}
          {settings && (
            <>
              <fieldset className="space-y-4 p-5" disabled={save.isPending}>
                <div className="flex items-center justify-between gap-2">
                  <h3 className="font-semibold">DeepSeek 与预算</h3>
                  <span className="flex items-center gap-1.5 text-xs text-ink-secondary">
                    <StatusDot tone={keyConfigured ? 'ok' : 'warn'} />{keyConfigured ? '已配置密钥' : '待配置密钥'}
                  </span>
                </div>
                <div className="space-y-2">
                  <div className="flex items-center justify-between gap-3">
                    <span className="text-[13px] text-ink-secondary">DeepSeek API Key</span>
                    <button
                      type="button" className="text-[13px] font-medium text-accent hover:underline"
                      onClick={() => {
                        setEditingKey(!editingKey)
                        change('deepseek_api_key', '')
                      }}
                    >
                      {editingKey ? '取消更改' : keyConfigured ? '更换密钥' : '配置密钥'}
                    </button>
                  </div>
                  {editingKey && (
                    <Input
                      autoFocus type="password" autoComplete="new-password" spellCheck={false}
                      className="h-9" aria-label="新 DeepSeek API Key"
                      placeholder="输入新密钥，留空不变"
                      onChange={(e) => change('deepseek_api_key', e.target.value.trim())}
                    />
                  )}
                </div>
                <label className="block space-y-1.5 text-[13px] text-ink-secondary">
                  <span>主力模型</span>
                  <Select
                    className="h-9 w-full text-sm text-ink"
                    value={model}
                    onChange={(e) => change('deepseek_primary_model', e.target.value)}
                  >
                    {model && !MODELS.includes(model) && <option value={model}>{model}</option>}
                    {MODELS.map((m) => <option key={m}>{m}</option>)}
                  </Select>
                </label>
                {numericFields(BUDGET)}
                <p className="text-xs text-ink-secondary">上限设为 0 会暂停模型调用。</p>
              </fieldset>
              <fieldset className="space-y-4 p-5" disabled={save.isPending}>
                <div className="flex items-center justify-between gap-2">
                  <h3 className="font-semibold">BOSS 直聘巡检</h3>
                  <span className="flex items-center gap-1.5 text-xs text-ink-secondary">
                    <StatusDot tone={browserReady ? 'ok' : 'neutral'} />
                    Ego Lite {health.isError || !health.data ? '状态未知' : browserReady ? '可用' : '不可用'}
                  </span>
                </div>
                {numericFields(CHECKS)}
                <p className="text-xs text-ink-secondary">回复轮数只能调低，避免扩大自动回复范围。</p>
                <div className="flex items-center justify-between gap-4">
                  <span>Windows 桌面通知</span>
                  <Switch
                    ariaLabel="Windows 桌面通知"
                    disabled={save.isPending}
                    checked={changes.windows_toast_enabled ?? settings.windows_toast_enabled}
                    onCheckedChange={(v) => change('windows_toast_enabled', v)}
                  />
                </div>
                <div className="rounded-xl bg-muted px-3.5 py-3 text-[13px] leading-6 text-ink-secondary">
                  <p>只跟进你已授权的会话。换微信、约面试时会提醒你接手。</p>
                  <button
                    type="button"
                    className="mt-1 inline-flex items-center gap-1 font-medium text-accent hover:underline disabled:opacity-50"
                    disabled={dirty}
                    title={dirty ? '请先保存设置或取消更改' : undefined}
                    onClick={() => { setOpen(false); setActiveTab('boss') }}
                  >
                    查看会话与跟进权限 <ArrowRight size={14} />
                  </button>
                </div>
              </fieldset>
            </>
          )}
        </div>
        <footer className="shrink-0 space-y-3 border-t border-line px-5 py-4">
          {showError && save.error && (
            <p role="alert" className="break-words text-[13px] text-[var(--status-err)]">
              保存失败：{changes.deepseek_api_key
                ? save.error.message.replaceAll(changes.deepseek_api_key, '***')
                : save.error.message}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" size="md" disabled={save.isPending} onClick={() => setOpen(false)}>取消</Button>
            <Button type="submit" variant="primary" size="md" loading={save.isPending} disabled={!settings || !!error || !dirty}>
              <Save size={15} /> 保存配置
            </Button>
          </div>
        </footer>
      </form>
    </dialog>
  )
}
