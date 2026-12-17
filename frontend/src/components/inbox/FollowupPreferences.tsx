import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '@/api/client'
import { Button, Switch } from '@/components/ui/primitives'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { BossSyncStatus } from '@/types/api'
import { InboxDialog } from './InboxDialog'

type Limits = 'auto_sync_enabled' | 'reply_mode' | 'auto_send_resume'

export function FollowupPreferences({ status, onDismiss }: {
  status: BossSyncStatus
  onDismiss: () => void
}) {
  const queryClient = useQueryClient()
  const pushToast = useWorkbenchStore((s) => s.pushToast)
  const [off, setOff] = useState<Partial<Record<Limits, boolean>>>({})
  const limits: Array<[Limits, string, boolean]> = [
    ['auto_sync_enabled', '定时巡检与会话监听', status.auto_sync_enabled],
    ['reply_mode', '允许自动回复常规问题', status.reply_mode !== 'draft_only'],
    ['auto_send_resume', 'HR 明确索要时自动发简历', status.auto_send_resume],
  ]
  const patch: Parameters<typeof api.updateBossSyncConfig>[0] = {}
  if (off.auto_sync_enabled) patch.auto_sync_enabled = false
  if (off.reply_mode) patch.reply_mode = 'draft_only'
  if (off.auto_send_resume) patch.auto_send_resume = false

  const save = useMutation({
    mutationFn: () => api.updateBossSyncConfig(patch),
    onSuccess: (next) => {
      queryClient.setQueryData(['boss-sync-status'], next)
      queryClient.invalidateQueries({ queryKey: ['settings'] })
      queryClient.invalidateQueries({ queryKey: ['boss-sync-status'] })
      pushToast({ level: 'success', title: '已保存跟进设置' })
      onDismiss()
    },
  })

  return (
    <InboxDialog title="跟进设置" busy={save.isPending} onDismiss={onDismiss}>
      <fieldset className="space-y-3" disabled={save.isPending}>
        <legend className="font-medium">全局限制</legend>
        <p className="text-[13px] leading-5 text-ink-secondary">
          {status.watch_message && <>{status.watch_message}<br /></>}
          仅监听已授权、已核实的 BOSS 聊天窗口内可见的会话。发现变化后会重新读取并核对，定时巡检补充检查，消息可能延迟。
          这里只能收紧权限。普通回复、按需发简历和主动发附件分别授权。要单独开启按需发送，请暂停新增后到「投递方案」核对并恢复。
        </p>
        {limits.map(([key, label, allowed]) => (
          <div key={key} className="flex items-center justify-between gap-2">
            <span>{label}</span>
            <Switch ariaLabel={label} checked={allowed && !off[key]} disabled={!allowed || save.isPending}
              onCheckedChange={(checked) => setOff({ ...off, [key]: !checked })} />
          </div>
        ))}
        {off.auto_sync_enabled && (
          <p className="text-[13px] text-[var(--status-warn)]">保存后将同时停止所有会话的定时巡检和监听。</p>
        )}
      </fieldset>
      {save.error && <p role="alert" className="mt-3 text-[var(--status-err)]">{save.error.message}</p>}
      <div className="mt-5 flex justify-end gap-2">
        <Button disabled={save.isPending} onClick={onDismiss}>取消</Button>
        <Button variant="primary" disabled={!Object.keys(patch).length} loading={save.isPending}
          onClick={() => save.mutate()}>保存设置</Button>
      </div>
    </InboxDialog>
  )
}
