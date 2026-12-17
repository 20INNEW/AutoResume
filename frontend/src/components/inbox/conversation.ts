import { needsHandoff } from '@/lib/boss'
import { BOSS_GOAL_STATUS_META, BOSS_STATUS_META } from '@/lib/labels'
import type { BossConversation, BossSyncStatus } from '@/types/api'

export function recipient(chat: BossConversation) {
  return [chat.company_name, chat.hr_name, chat.job_title].filter(Boolean).join(' · ')
}

export function isClosed(chat: BossConversation) {
  return chat.status_enum === 'rejected' || chat.goal_status === 'closed_rejected'
}

// Keep sensitive requests on BOSS even if taking over changes goal_status to paused_by_user.
export function onPlatformOnly(chat: BossConversation) {
  const last = chat.thread_messages.at(-1)
  const request = [chat.handoff_reason, chat.last_message_preview, last?.text].join(' ')
  return chat.interview_scheduled || chat.wechat_exchanged ||
    chat.status_enum === 'interview_invite' ||
    ['interview_scheduling', 'interview_scheduled', 'wechat_requested', 'wechat_exchanged'].includes(chat.goal_status) ||
    ['interview_card', 'wechat_request', 'wechat_exchanged'].includes(last?.msg_type ?? '') ||
    /微信|约面|面试邀请|面试时间|安排面试|联系方式|交换电话|wechat|interview/i.test(request) ||
    chat.handoff_reason.includes('面试')
}

// Read-only scans leave autopilot_enabled false, even for conversations covered by
// today's separate file grant. Never infer that binding from a name or message.
export function handlesResumeRequests(chat: BossConversation, campaignId?: string) {
  return !!campaignId && chat.resume_request_campaign_id === campaignId &&
    ['active', 'resume_requested', 'screening_qa'].includes(chat.goal_status) &&
    !['human_review', 'verify_delivery'].includes(chat.next_action) &&
    !chat.resume_sent && !chat.handoff_reason && !isClosed(chat) && !onPlatformOnly(chat) &&
    chat.status_enum !== 'written_test'
}

export function chatLabel(chat: BossConversation, campaignId?: string) {
  if (isClosed(chat)) return '已结束'
  if (chat.interview_scheduled) return '已约面试'
  if (chat.wechat_exchanged) return '已换微信'
  if (needsHandoff(chat)) return '需人工'
  if (handlesResumeRequests(chat, campaignId)) return '按需发简历'
  if (chat.source && !chat.autopilot_enabled && chat.goal_status!=='paused_by_user') return '仅同步'
  if (!chat.autopilot_enabled) return '已接管'
  if (chat.goal_status === 'screening_qa') return '常规问答'
  if (chat.goal_status !== 'active') return BOSS_GOAL_STATUS_META[chat.goal_status]?.label || '待查看'
  if (chat.status_enum === 'sent') return '已发消息'
  if (chat.status_enum === 'other') return '待查看'
  return BOSS_STATUS_META[chat.status_enum]?.label || '待查看'
}

export function lastMessage(chat: BossConversation) {
  return chat.last_message_preview || chat.thread_messages.at(-1)?.text || chat.conversation_summary
}

// Don't use updated_at: a background refresh or an ownership change need not mean a new message.
export function messageVersion(chat: BossConversation) {
  const last = chat.thread_messages.at(-1)
  return JSON.stringify([
    chat.id, chat.external_chat_id, recipient(chat), chat.last_msg_hash,
    chat.last_message_sender, chat.last_message_preview, last?.mid, last?.sender,
    last?.text, last?.time, last?.msg_type, chat.auto_reply_count,
  ])
}

export function syncIssue(status?: BossSyncStatus) {
  if (!status) return ''
  if (status.last_sync_status === 'awaiting_human') {
    return status.last_sync_message || '请在 BOSS 直聘完成登录或验证'
  }
  if (['idle', 'ok', 'no_change', 'success', 'synced', 'completed', 'running', 'syncing', 'paused', 'disabled'].includes(status.last_sync_status)) {
    return ''
  }
  return status.last_sync_message || '上次巡检未确认成功，请重新同步'
}
