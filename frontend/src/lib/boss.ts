import type { ApplyCampaign, BossConversation, BossSyncStatus, HealthStatus } from '@/types/api'

export function dailyBudgetFull(health?: HealthStatus) {
  return !!health && health.today_cost_rmb + health.reserved_rmb >= health.daily_budget_rmb
}

export function needsHandoff(chat: BossConversation) {
  if (chat.goal_status === 'needs_human') return true
  if (chat.wechat_exchanged || chat.interview_scheduled || chat.goal_status === 'closed_rejected') return false
  return chat.goal_status === 'wechat_requested' || chat.goal_status === 'interview_scheduling' ||
    chat.status_enum === 'interview_invite' || (chat.needs_attention && !!chat.handoff_reason)
}

export function syncBlocked(sync: BossSyncStatus) {
  return !['idle', 'ok', 'success', 'no_change', 'synced', 'completed', 'running', 'syncing', 'paused', 'disabled'].includes(sync.last_sync_status)
}

const watchLabels: Record<BossSyncStatus['watch_status'], string> = {
  off: '监听未开启',
  waiting: '等待监听',
  watching: '正在监听可见会话',
  pending: '发现变化，等待读取',
  fallback: '监听不可用，改用巡检',
  blocked: '监听受阻',
}

export function watchLabel(sync: BossSyncStatus) {
  return sync.auto_sync_enabled ? watchLabels[sync.watch_status] : '巡检与监听已关闭'
}

export function canFollow(campaign?: ApplyCampaign | null, sync?: BossSyncStatus) {
  if (sync?.sync_scope==='all') return !!(campaign?.authorized && !campaign.dry_run && sync.inbox_authorized && sync.auto_sync_enabled && !syncBlocked(sync) && sync.reply_mode!=='draft_only')
  return !!(campaign?.authorized && campaign.authorization_status !== 'stopped' && !campaign.dry_run && campaign.strategy.auto_reply &&
    sync?.auto_sync_enabled && !syncBlocked(sync) && sync.reply_mode !== 'draft_only')
}

// This permission never enables ordinary replies or the "return to AI" action.
export function resumeRequestsOnly(campaign?: ApplyCampaign | null, sync?: BossSyncStatus) {
  return !!(campaign?.authorized && campaign.authorization_status !== 'stopped' && !campaign.dry_run &&
    !campaign.strategy.auto_reply && campaign.strategy.auto_send_resume &&
    sync?.auto_sync_enabled && !syncBlocked(sync) && sync.reply_mode === 'draft_only' && sync.auto_send_resume)
}
