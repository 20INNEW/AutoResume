import type { DotTone } from '@/components/ui/primitives'
import type {
  ApplicationStage,
  BossChatStatus,
  BossGoalStatus,
  BossGreetingMode,
  BossReplyMode,
  HrActiveFilter,
  JobChannel,
  ProfileCategory,
} from '@/types/api'

export const STAGE_META: Record<
  ApplicationStage,
  { label: string; tone: DotTone; order: number }
> = {
  applied: { label: '已投递', tone: 'neutral', order: 0 },
  viewed: { label: '已查看', tone: 'neutral', order: 1 },
  screening: { label: '初筛中', tone: 'accent', order: 2 },
  written_test: { label: '笔试 / 测评', tone: 'accent', order: 3 },
  interview_1: { label: '一面', tone: 'accent', order: 4 },
  interview_2: { label: '二面 / 复试', tone: 'accent', order: 5 },
  hr_interview: { label: 'HR 终面', tone: 'warn', order: 6 },
  offer: { label: 'Offer / OC', tone: 'ok', order: 7 },
  rejected: { label: '已终止', tone: 'err', order: 8 },
}

export const STAGE_ORDER: ApplicationStage[] = [
  'applied',
  'viewed',
  'screening',
  'written_test',
  'interview_1',
  'interview_2',
  'hr_interview',
  'offer',
]

export const CHANNEL_LABEL: Record<JobChannel, string> = {
  boss: 'Boss直聘',
  portal: '企业官网',
  liepin: '猎聘',
  zhilian: '智联',
}

export const BOSS_STATUS_META: Record<
  BossChatStatus,
  { label: string; tone: DotTone; priority: number }
> = {
  interview_invite: { label: '约面试', tone: 'ok', priority: 1 },
  written_test: { label: '发笔试', tone: 'accent', priority: 2 },
  asking_resume: { label: '索要简历', tone: 'warn', priority: 3 },
  follow_up: { label: '待追问', tone: 'accent', priority: 4 },
  read: { label: '已读', tone: 'neutral', priority: 5 },
  sent: { label: '已投递', tone: 'neutral', priority: 6 },
  rejected: { label: '不合适', tone: 'err', priority: 7 },
  other: { label: '其他', tone: 'neutral', priority: 8 },
}

export const BOSS_GOAL_STATUS_META: Record<
  BossGoalStatus,
  { label: string; tone: DotTone; priority: number }
> = {
  interview_scheduled: { label: '已约面试', tone: 'ok', priority: 0 },
  wechat_exchanged: { label: '已换微信', tone: 'ok', priority: 1 },
  needs_human: { label: '需人工', tone: 'warn', priority: 2 },
  interview_scheduling: { label: '约面中', tone: 'accent', priority: 3 },
  wechat_requested: { label: '待换微信', tone: 'accent', priority: 4 },
  resume_requested: { label: '待发简历', tone: 'warn', priority: 5 },
  screening_qa: { label: '跟进中', tone: 'accent', priority: 6 },
  active: { label: '待推进', tone: 'neutral', priority: 7 },
  paused_by_user: { label: '已暂停', tone: 'neutral', priority: 8 },
  closed_rejected: { label: '已结束', tone: 'err', priority: 9 },
}

export const BOSS_REPLY_MODE_LABEL: Record<BossReplyMode, string> = {
  draft_only: '仅草拟',
  semi_auto: '半自动',
  full_auto: '全自动跟进',
}

export const PROFILE_CATEGORY_LABEL: Record<ProfileCategory, string> = {
  basic: '基础信息',
  education: '教育背景',
  preference: '求职意向',
  custom_qa: '网申记忆问答',
}

export const MATCHED_TIER_META: Record<
  'core' | 'adjacent' | 'stretch',
  { label: string; tone: DotTone }
> = {
  core: { label: '核心匹配', tone: 'ok' },
  adjacent: { label: '拓展方向', tone: 'accent' },
  stretch: { label: '冲刺方向', tone: 'warn' },
}

export const COMPANY_SIZE_LABEL: Record<string, string> = {
  big: '大厂',
  mid: '中厂',
  small: '小厂',
  startup: '初创',
}

export const RECRUITMENT_TYPE_LABEL: Record<string, string> = {
  intern: '实习',
  campus: '应届 / 校招',
  autumn: '秋招',
  spring: '春招',
  social: '社招',
}

export function formatRecruitmentType(code?: string | null): string {
  if (!code) return ''
  const key = code.trim().toLowerCase()
  return RECRUITMENT_TYPE_LABEL[key] ?? code.trim()
}

export function formatCompanySize(size?: string | null): string {
  if (!size) return ''
  const key = size.trim().toLowerCase()
  return COMPANY_SIZE_LABEL[key] ?? size.trim()
}

export const HR_ACTIVE_FILTER_LABEL: Record<HrActiveFilter, string> = {
  all: '不限',
  online: '在线 / 刚刚活跃',
  today: '今日活跃',
  '3days': '3日内活跃',
  week: '本周活跃',
  month: '本月活跃',
}

export const BOSS_GREETING_MODE_LABEL: Record<BossGreetingMode, string> = {
  custom_only: 'AI 定制招呼语',
  boss_default: 'Boss 默认招呼语',
  auto: '自动匹配',
}

export function formatHrActiveFilter(value?: string | null): string {
  if (!value) return '不限'
  const key = value.trim().toLowerCase() as HrActiveFilter
  return HR_ACTIVE_FILTER_LABEL[key] ?? value.trim()
}

export function formatBossGreetingMode(value?: string | null): string {
  if (!value) return 'AI 定制招呼语'
  const key = value.trim().toLowerCase() as BossGreetingMode
  return BOSS_GREETING_MODE_LABEL[key] ?? value.trim()
}

export const LLM_PURPOSE_LABEL: Record<string, string> = {
  market_analysis: '简历市场诊断',
  market_analysis_retry: '简历诊断重试',
  market_web_search: '联网岗位检索',
  resume_parse: '简历结构解析',
  resume_vision_ocr: '简历图片 OCR',
  copilot_chat: '对话策略助手',
  chat_copilot: '对话策略助手',
  cua_agent_step: '自主浏览器操控 (CU)',
  cu_agent_step: '自主浏览器操控 (CU)',
  cu_agent: '自主浏览器操控 (CU)',
  cua_loop: '自主浏览器操控 (CU)',
  portal_discovery: '官网岗位发现',
  portal_discovery_search: '官网入口检索',
  l2_portal_form_fill: '官网表单规划 (L2)',
  l3_visual_cua: '视觉操控定位 (L3)',
  boss_mass_apply_greeting: 'Boss 招呼语生成',
  boss_cu_prepare_opening: 'BOSS 招呼底稿生成',
  boss_cu_match: 'BOSS 岗位评估与匹配句',
  boss_cu_rewrite: 'BOSS 文案与决策纠错',
  boss_cu_decide_job: 'BOSS 岗位评估与招呼生成',
  boss_cu_search_jobs: 'BOSS 岗位检索',
  boss_cu_read_details: 'BOSS 筛选核对与岗位排序',
  boss_chat_classify: 'Boss 会话分类',
  boss_chat_classify_and_draft: 'Boss 会话分类与草稿',
  boss_inbox_backfill: '历史会话补回',
  boss_inbox_summary: '会话摘要',
  boss_long_horizon_reply: 'Boss 长程跟进决策',
  widget_generation: '专属进度组件生成',
  progress_widget_gen: '专属进度组件生成',
}

export function formatLlmPurpose(purpose?: string | null): string {
  if (!purpose) return '通用调用'
  return LLM_PURPOSE_LABEL[purpose] || purpose
}

export function formatModelWithEffort(model?: string | null, effort?: string | null): string {
  const m = (model || '').trim() || 'deepseek-flash'
  const e = (effort || '').trim().toLowerCase()
  if (!e || e === 'none') return m
  if (e === 'low') return `${m} · 轻思考`
  if (e === 'medium') return `${m} · 中思考`
  if (e === 'high') return `${m} · 深度思考`
  return `${m} · ${e}`
}
