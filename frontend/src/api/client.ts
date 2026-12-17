import { safeJsonParse } from '@/lib/utils'
import type {
  AgentBrowserState,
  AnalyticsOverview,
  ApplyCampaign,
  AppSettings,
  ApplicationItem,
  BossConversation,
  BossDeliveryReadiness,
  BossGoalStatus,
  BossGreetingMode,
  BossInterviewDetails,
  BossMilestonesSummary,
  BossReplyMode,
  BossSyncStatus,
  BossThreadMessage,
  CampaignQueueItem,
  CampaignQueueResponse,
  ReviewPage,
  CampaignStrategy,
  CanvasTab,
  ChatHistoryResponse,
  ChatMessage,
  ChatSendResponse,
  CuTaskPayload,
  CuTaskStatus,
  CuTaskStep,
  HealthStatus,
  HrActiveFilter,
  LlmUsageRecord,
  MarketInsight,
  MatchedRole,
  PiiPreviewResponse,
  ProfileField,
  ProgressData,
  ProjectRewriteItem,
  RecommendedPosition,
  Resume,
  ResumeStructured,
  ResumeUploadResponse,
} from '@/types/api'

class ApiError extends Error {
  status: number
  detail?: unknown

  constructor(message: string, status: number, detail?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const isFormData = typeof FormData !== 'undefined' && init?.body instanceof FormData
  const headers: Record<string, string> = isFormData
    ? {}
    : { 'Content-Type': 'application/json' }

  const res = await fetch(path, {
    ...init,
    headers: {
      ...headers,
      ...(init?.headers as Record<string, string> | undefined),
    },
  })

  const text = await res.text()
  let parsed: unknown = null
  if (text) {
    try {
      parsed = JSON.parse(text)
    } catch {
      parsed = text
    }
  }

  if (!res.ok) {
    const errObj = parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null
    const detailMsg =
      typeof errObj?.detail === 'string' && errObj.detail
        ? errObj.detail
        : typeof errObj?.message === 'string' && errObj.message
          ? errObj.message
          : `请求失败 (${res.status})`
    throw new ApiError(detailMsg, res.status, parsed)
  }

  return parsed as T
}

function unwrapArray<T>(raw: unknown, ...keys: string[]): T[] {
  if (Array.isArray(raw)) return raw as T[]
  if (raw && typeof raw === 'object') {
    const obj = raw as Record<string, unknown>
    for (const key of [...keys, 'items', 'data', 'results']) {
      if (Array.isArray(obj[key])) return obj[key] as T[]
    }
  }
  return []
}

const VALID_HR_FILTERS = new Set<HrActiveFilter>(['all', 'online', 'today', '3days', 'week', 'month'])
const VALID_GREETING_MODES = new Set<BossGreetingMode>(['custom_only', 'boss_default', 'auto'])

export function normalizeHrActiveFilter(raw: unknown): HrActiveFilter {
  const val = String(raw ?? 'all').trim().toLowerCase() as HrActiveFilter
  return VALID_HR_FILTERS.has(val) ? val : 'all'
}

export function normalizeBossGreetingMode(raw: unknown): BossGreetingMode {
  const val = String(raw ?? 'custom_only').trim().toLowerCase() as BossGreetingMode
  return VALID_GREETING_MODES.has(val) ? val : 'custom_only'
}

export function normalizeCuTaskPayload(raw: unknown): CuTaskPayload {
  const obj = safeJsonParse<Record<string, unknown>>(raw, {})
  const statusRaw = String(obj.status ?? 'running').trim().toLowerCase()
  const status: CuTaskStatus =
    statusRaw === 'running' ||
    statusRaw === 'completed' ||
    statusRaw === 'handed_off' ||
    statusRaw === 'stopped' ||
    statusRaw === 'failed'
      ? statusRaw
      : statusRaw === 'done' || statusRaw === 'success'
        ? 'completed'
        : statusRaw === 'error'
          ? 'failed'
          : 'running'

  const rawSteps = Array.isArray(obj.steps) ? obj.steps : []
  const steps: CuTaskStep[] = rawSteps
    .filter((s): s is Record<string, unknown> => Boolean(s && typeof s === 'object'))
    .map((s, idx) => {
      const stRaw = String(s.status ?? 'ok').trim().toLowerCase()
      const stepStatus: CuTaskStep['status'] =
        stRaw === 'running' ||
        stRaw === 'ok' ||
        stRaw === 'done' ||
        stRaw === 'handed_off' ||
        stRaw === 'stopped' ||
        stRaw === 'error' ||
        stRaw === 'failed' ||
        stRaw === 'warning'
          ? stRaw
          : stRaw === 'completed' || stRaw === 'success'
            ? 'ok'
            : 'ok'
      const label = String(s.label ?? s.action ?? s.tool ?? `步骤 ${idx + 1}`).trim()
      return {
        index: typeof s.index === 'number' && Number.isFinite(s.index) ? s.index : idx + 1,
        tool: s.tool ? String(s.tool) : undefined,
        label,
        status: stepStatus,
        detail: s.detail ? String(s.detail) : undefined,
        url: s.url ? String(s.url) : undefined,
        screenshot_url: s.screenshot_url ? String(s.screenshot_url) : null,
        timestamp: s.timestamp ? String(s.timestamp) : undefined,
      }
    })

  const costRaw = obj.cost_rmb != null ? Number(obj.cost_rmb) : undefined
  const finalScreenshot =
    obj.final_screenshot_url != null && String(obj.final_screenshot_url).trim()
      ? String(obj.final_screenshot_url).trim()
      : obj.latest_screenshot_url != null && String(obj.latest_screenshot_url).trim()
        ? String(obj.latest_screenshot_url).trim()
        : null

  return {
    cua_task_id: String(obj.cua_task_id ?? obj.task_id ?? obj.id ?? ''),
    goal: String(obj.goal ?? obj.title ?? '自主浏览器操作').trim(),
    status,
    start_url: obj.start_url ? String(obj.start_url) : null,
    space_name: obj.space_name ? String(obj.space_name) : null,
    space_id: typeof obj.space_id === 'number' ? obj.space_id : null,
    step_count:
      typeof obj.step_count === 'number' && Number.isFinite(obj.step_count)
        ? obj.step_count
        : steps.length,
    max_steps:
      typeof obj.max_steps === 'number' && Number.isFinite(obj.max_steps)
        ? obj.max_steps
        : 16,
    steps,
    summary: obj.summary ? String(obj.summary).trim() : undefined,
    final_screenshot_url: finalScreenshot,
    cost_rmb: costRaw != null && Number.isFinite(costRaw) ? costRaw : undefined,
    hitl_reason: obj.hitl_reason ? String(obj.hitl_reason).trim() : null,
    error: obj.error ? String(obj.error).trim() : null,
    created_at: obj.created_at ? String(obj.created_at) : undefined,
    updated_at: obj.updated_at ? String(obj.updated_at) : undefined,
  }
}

export function normalizeStrategy(raw: unknown): CampaignStrategy {
  const s = safeJsonParse<Record<string, unknown>>(raw, {})
  const strArr = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : [])
  const rawChannels = strArr(s.channels).filter((c): c is 'boss' | 'portal' => c === 'boss' || c === 'portal')
  const rawSizes = strArr(s.company_sizes).filter(Boolean)
  return {
    target_roles: strArr(s.target_roles),
    target_cities: strArr(s.target_cities),
    excluded_cities: strArr(s.excluded_cities),
    target_industries: strArr(s.target_industries),
    recruitment_types: strArr(s.recruitment_types),
    experience_levels: strArr(s.experience_levels),
    degree_requirements: strArr(s.degree_requirements),
    salary_min_k: s.salary_min_k != null && s.salary_min_k !== '' ? Number(s.salary_min_k) : null,
    salary_min_daily:
      s.salary_min_daily != null && s.salary_min_daily !== '' ? Number(s.salary_min_daily) : null,
    min_match_score:
      s.min_match_score != null && s.min_match_score !== ''
        ? Math.min(100, Math.max(0, Number(s.min_match_score)))
        : 60,
    allow_negotiable_salary: s.allow_negotiable_salary !== false,
    company_sizes: rawSizes.length ? rawSizes : ['big', 'mid', 'small', 'startup'],
    prefer_small_mid_first: s.prefer_small_mid_first === true,
    excluded_keywords: strArr(s.excluded_keywords),
    priority_companies: strArr(s.priority_companies),
    channels: rawChannels.length > 0 ? rawChannels : ['boss'],
    daily_limit: Number(s.daily_limit ?? 30),
    auto_submit_portal: false,
    fill_quota: s.fill_quota === true,
    repeat_daily: s.repeat_daily === true,
    auto_reply: s.auto_reply === true,
    auto_send_resume: s.auto_send_resume === true,
    send_resume_on_match: s.send_resume_on_match === true,
    preferences_reviewed: s.preferences_reviewed === true,
    hr_active_filter: normalizeHrActiveFilter(s.hr_active_filter),
    boss_greeting_mode: normalizeBossGreetingMode(s.boss_greeting_mode),
  }
}

// A legacy "applied" result alone isn't proof that a greeting or attachment was sent.
function normalizeDeliveryStage(stage: unknown, status: CampaignQueueItem['status']): CampaignQueueItem['delivery_stage'] {
  switch (stage) {
    case 'pending_review': case 'skipped': case 'opened': case 'greeted':
    case 'resume_sent': case 'uncertain': case 'failed':
      return stage
    default:
      if (status === 'failed' || status === 'skipped') return status
      return status === 'applied' ? 'uncertain' : 'pending_review'
  }
}

function normalizeCampaign(raw: unknown): ApplyCampaign | null {
  if (!raw || typeof raw !== 'object') return null
  const c = raw as Record<string, unknown>
  if (!c.id) return null
  return {
    id: String(c.id),
    authorized: c.authorized === true,
    dry_run: c.dry_run === true,
    authorization_status:
      c.authorization_status === 'active' || c.authorization_status === 'paused' ||
      c.authorization_status === 'stopped' ? c.authorization_status : 'none',
    confirmation_token: String(c.confirmation_token ?? ''),
    missing_fields: Array.isArray(c.missing_fields) ? c.missing_fields.map(String) : [],
    resume_id: c.resume_id != null ? String(c.resume_id) : null,
    status: String(c.status ?? 'draft') as ApplyCampaign['status'],
    strategy: normalizeStrategy(c.strategy ?? c.strategy_json),
    discovered_count: Number(c.discovered_count ?? 0),
    applied_count: Number(c.applied_count ?? 0),
    skipped_count: Number(c.skipped_count ?? 0),
    failed_count: Number(c.failed_count ?? 0),
    summary_log: String(c.summary_log ?? ''),
    created_at: String(c.created_at ?? new Date().toISOString()),
    updated_at: String(c.updated_at ?? c.created_at ?? new Date().toISOString()),
  }
}

function normalizeChatMessage(raw: Record<string, unknown>): ChatMessage {
  const payload = safeJsonParse<Record<string, unknown> | null>(
    raw.card_payload ?? raw.card_payload_json,
    null
  )
  return {
    id: String(raw.id ?? `${Date.now()}-${Math.random()}`),
    role: (String(raw.role ?? 'assistant') as ChatMessage['role']),
    content: String(raw.content ?? ''),
    card_type: (raw.card_type ? String(raw.card_type) : null) as ChatMessage['card_type'],
    card_payload: payload,
    created_at: String(raw.created_at ?? new Date().toISOString()),
  }
}

function normalizeResume(r: Record<string, unknown>): Resume {
  const structuredRaw = r.structured ?? r.structured_json ?? {}
  return {
    id: (r.id as number | string) ?? '',
    title: String(r.title ?? r.file_name ?? '未命名简历'),
    target_role: String(r.target_role ?? ''),
    file_path: String(r.file_path ?? ''),
    file_name: r.file_name ? String(r.file_name) : undefined,
    raw_text: r.raw_text ? String(r.raw_text) : undefined,
    structured_json: safeJsonParse<ResumeStructured>(structuredRaw, {}),
    is_default: Boolean(r.is_default),
    created_at: String(r.created_at ?? new Date().toISOString()),
  }
}

function isHttpUrl(url: unknown): url is string {
  return typeof url === 'string' && /^https?:\/\/\S+$/i.test(url.trim())
}

function normalizeMatchedRoles(raw: unknown): MatchedRole[] {
  const arr = safeJsonParse<unknown>(raw, [])
  if (!Array.isArray(arr)) return []
  const items: MatchedRole[] = []
  arr.forEach((item, idx) => {
    if (!item || typeof item !== 'object') return
    const obj = item as Record<string, unknown>
    const role = String(obj.role ?? obj.title ?? obj.name ?? '').trim()
    if (!role) return
    const rawTier = String(obj.tier ?? 'adjacent').toLowerCase()
    const tier: MatchedRole['tier'] =
      rawTier === 'core' || rawTier === 'adjacent' || rawTier === 'stretch' ? rawTier : 'adjacent'
    const scoreRaw = Number(obj.match_score ?? obj.score ?? 70)
    const matchScore = Number.isFinite(scoreRaw) ? Math.min(100, Math.max(0, Math.round(scoreRaw))) : 70
    const rawHighlights = Array.isArray(obj.matched_highlights) ? obj.matched_highlights : []
    const rawGaps = Array.isArray(obj.gap_notes) ? obj.gap_notes : []
    items.push({
      id: String(obj.id ?? `role-${idx + 1}`),
      role,
      match_score: matchScore,
      tier,
      selected: obj.selected !== false,
      why_match: String(obj.why_match ?? obj.reason ?? '').trim(),
      matched_highlights: rawHighlights.map(String).filter(Boolean),
      gap_notes: rawGaps.map(String).filter(Boolean),
      typical_companies: String(obj.typical_companies ?? '').trim(),
    })
  })
  return items.sort((a, b) => b.match_score - a.match_score)
}

function normalizeRecommendedPositions(raw: unknown): RecommendedPosition[] {
  const arr = safeJsonParse<unknown>(raw, [])
  if (!Array.isArray(arr)) return []
  const items: RecommendedPosition[] = []
  for (const item of arr) {
    if (!item || typeof item !== 'object') continue
    const obj = item as Record<string, unknown>
    const title = String(obj.title ?? obj.job_title ?? '').trim()
    if (!title) continue
    const cleanUrl = isHttpUrl(obj.url ?? obj.job_url) ? String(obj.url ?? obj.job_url).trim() : ''
    const rawUrlKind = String(obj.url_kind ?? '')
    const urlKind: RecommendedPosition['url_kind'] = cleanUrl
      ? rawUrlKind === 'list'
        ? 'list'
        : 'detail'
      : ''
    const rawSkills = obj.matched_skills
    items.push({
      title,
      company: obj.company ? String(obj.company).trim() : undefined,
      company_size: obj.company_size ? String(obj.company_size).trim() : undefined,
      city: obj.city ? String(obj.city).trim() : undefined,
      salary_range: obj.salary_range ? String(obj.salary_range).trim() : undefined,
      match_score: obj.match_score != null ? Number(obj.match_score) : undefined,
      matched_skills: Array.isArray(rawSkills) ? rawSkills.map(String).filter(Boolean) : [],
      reason: obj.reason ? String(obj.reason).trim() : undefined,
      url: cleanUrl || undefined,
      url_kind: urlKind,
      source_title: obj.source_title ? String(obj.source_title).trim() : undefined,
      kind: cleanUrl ? 'opening' : obj.kind === 'opening' ? 'direction' : 'direction',
    })
  }
  return items
}

function normalizeProjectRewrites(raw: unknown): ProjectRewriteItem[] {
  const arr = safeJsonParse<unknown>(raw, [])
  if (!Array.isArray(arr)) return []
  const items: ProjectRewriteItem[] = []
  for (const item of arr) {
    if (!item || typeof item !== 'object') continue
    const obj = item as Record<string, unknown>
    const projectName = String(obj.project_name ?? obj.name ?? '').trim()
    if (!projectName) continue
    const rawComps = Array.isArray(obj.comparisons) ? obj.comparisons : []
    const comparisons = rawComps
      .filter((c): c is Record<string, unknown> => Boolean(c && typeof c === 'object'))
      .map((c) => ({
        aspect: String(c.aspect ?? '核心要点').trim(),
        before: String(c.before ?? '').trim(),
        after: String(c.after ?? '').trim(),
        why: c.why ? String(c.why).trim() : undefined,
      }))
      .filter((c) => c.before && c.after)
    if (comparisons.length === 0) continue
    const rawTags = Array.isArray(obj.focus_tags) ? obj.focus_tags : []
    items.push({
      project_name: projectName,
      role_period: obj.role_period ? String(obj.role_period).trim() : undefined,
      diagnosis: obj.diagnosis ? String(obj.diagnosis).trim() : undefined,
      focus_tags: rawTags.map(String).filter(Boolean),
      comparisons,
    })
  }
  return items
}

export function normalizeBrowserControlState(raw: unknown): AgentBrowserState {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const statusStr = String(obj.status ?? 'idle')
  const status: AgentBrowserState['status'] =
    statusStr === 'controlling' ||
    statusStr === 'paused' ||
    statusStr === 'handed_off' ||
    statusStr === 'stopping'
      ? statusStr
      : 'idle'
  const rawStream = Array.isArray(obj.action_stream) ? obj.action_stream : []
  return {
    status,
    is_active: status !== 'idle',
    space_id: typeof obj.space_id === 'number' ? obj.space_id : null,
    space_name: String(obj.space_name ?? ''),
    page_label: String(obj.page_label ?? 'p1'),
    current_site: String(obj.current_site ?? ''),
    current_url: String(obj.current_url ?? ''),
    current_action: String(obj.current_action ?? ''),
    tier: obj.tier ? String(obj.tier) : null,
    campaign_id: obj.campaign_id ? String(obj.campaign_id) : null,
    task_id: obj.task_id ? String(obj.task_id) : null,
    hitl_reason: obj.hitl_reason ? String(obj.hitl_reason) : null,
    started_at: obj.started_at ? String(obj.started_at) : null,
    updated_at: obj.updated_at ? String(obj.updated_at) : null,
    latest_screenshot_url: obj.latest_screenshot_url ? String(obj.latest_screenshot_url) : null,
    latest_screenshot_at: obj.latest_screenshot_at ? String(obj.latest_screenshot_at) : null,
    action_stream: rawStream
      .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'))
      .map((x) => ({
        id: String(x.id ?? Math.random().toString(36).slice(2)),
        timestamp: String(x.timestamp ?? new Date().toISOString()),
        site: String(x.site ?? ''),
        url: String(x.url ?? ''),
        action: String(x.action ?? ''),
        tier: x.tier ? String(x.tier) : null,
        status: (String(x.status ?? 'ok') as AgentBrowserState['action_stream'][number]['status']),
        detail: x.detail ? String(x.detail) : '',
        duration_ms: typeof x.duration_ms === 'number' ? x.duration_ms : null,
      })),
    can_pause: Boolean(obj.can_pause ?? status === 'controlling'),
    can_resume: Boolean(obj.can_resume ?? (status === 'paused' || status === 'handed_off')),
    can_handoff: Boolean(obj.can_handoff ?? (status === 'controlling' || status === 'paused')),
    can_stop: Boolean(obj.can_stop ?? (status === 'controlling' || status === 'paused' || status === 'handed_off')),
  }
}

function normalizeInsight(raw: Record<string, unknown>): MarketInsight {
  const trendRaw = raw.trend_summary ?? raw.trend_summary_json ?? {}
  const trendSummary = safeJsonParse<MarketInsight['trend_summary']>(trendRaw, {})
  const sugRaw = raw.resume_suggestions ?? raw.resume_suggestions_json ?? []
  const srcRaw = raw.sources ?? raw.sources_json ?? []
  const parsedSug = safeJsonParse<unknown>(sugRaw, [])
  const suggestions = Array.isArray(parsedSug)
    ? parsedSug.map((item) =>
        typeof item === 'string'
          ? { category: '建议', priority: 'medium', title: item, detail: '' }
          : (item as MarketInsight['resume_suggestions'][number])
      )
    : []
  const parsedSrc = safeJsonParse<unknown>(srcRaw, [])
  const sources = Array.isArray(parsedSrc)
    ? parsedSrc.map((item) =>
        typeof item === 'string'
          ? { title: item, url: item }
          : (item as MarketInsight['sources'][number])
      )
    : []
  const matchedRoles = normalizeMatchedRoles(
    raw.matched_roles ?? trendSummary.matched_roles ?? []
  )
  const recommendedPositions = normalizeRecommendedPositions(
    raw.recommended_positions ?? trendSummary.recommended_positions ?? []
  )
  const projectRewrites = normalizeProjectRewrites(
    raw.project_rewrites ?? trendSummary.project_rewrites ?? []
  )

  return {
    id: (raw.id as number | string) ?? '',
    resume_id: (raw.resume_id as number | string | null) ?? null,
    target_role: String(raw.target_role ?? ''),
    city: String(raw.city ?? '全国'),
    trend_summary: {
      ...trendSummary,
      matched_roles: matchedRoles,
      recommended_positions: recommendedPositions,
      project_rewrites: projectRewrites,
    },
    matched_roles: matchedRoles,
    recommended_positions: recommendedPositions,
    project_rewrites: projectRewrites,
    resume_suggestions: suggestions,
    sources,
    created_at: String(raw.created_at ?? new Date().toISOString()),
  }
}

function normalizeApplication(raw: Record<string, unknown>): ApplicationItem {
  const progressRaw = raw.progress_data ?? raw.progress_data_json ?? {}
  const tplRaw = (raw.progress_template ?? raw.template ?? null) as Record<string, unknown> | null
  const stageNorm = String(raw.stage_normalized ?? 'applied') as ApplicationItem['stage_normalized']

  const widgetHtml =
    raw.widget_html != null
      ? String(raw.widget_html)
      : tplRaw?.widget_html != null
        ? String(tplRaw.widget_html)
        : null

  const rawRenderMode = String(raw.render_mode ?? tplRaw?.render_mode ?? (widgetHtml ? 'sandbox_html' : 'schema'))
  const renderMode: 'schema' | 'sandbox_html' =
    rawRenderMode === 'sandbox_html' && widgetHtml ? 'sandbox_html' : 'schema'

  return {
    id: (raw.id as number | string) ?? '',
    job_lead_id: (raw.job_lead_id as number | string | null) ?? null,
    channel: String(raw.channel ?? 'portal') as ApplicationItem['channel'],
    company_name: String(raw.company_name ?? ''),
    company_domain: String(raw.company_domain ?? ''),
    industry: String(raw.industry ?? '互联网'),
    job_title: String(raw.job_title ?? ''),
    city: raw.city ? String(raw.city) : undefined,
    salary_range: raw.salary_range ? String(raw.salary_range) : undefined,
    portal_url: String(raw.portal_url ?? ''),
    progress_url: String(raw.progress_url ?? raw.portal_url ?? ''),
    resume_id: (raw.resume_id as number | string | null) ?? null,
    stage_normalized: stageNorm,
    stage_label: raw.stage_label ? String(raw.stage_label) : undefined,
    stage_raw_label: String(raw.stage_raw_label ?? stageNorm),
    progress_data: safeJsonParse<ProgressData>(progressRaw, {}),
    render_mode: renderMode,
    widget_html: widgetHtml,
    template_version: Number(raw.template_version ?? tplRaw?.version ?? 1),
    last_dom_hash: raw.last_dom_hash ? String(raw.last_dom_hash) : null,
    applied_at: String(raw.applied_at ?? raw.created_at ?? new Date().toISOString()),
    last_scanned_at: raw.last_scanned_at ? String(raw.last_scanned_at) : null,
    updated_at: String(raw.updated_at ?? raw.applied_at ?? new Date().toISOString()),
    needs_submit_confirm: Boolean(raw.needs_submit_confirm),
    match_score: raw.match_score != null ? Number(raw.match_score) : null,
    company_size: raw.company_size ? String(raw.company_size) : undefined,
  }
}

function normalizeBossConversation(c: Record<string, unknown>): BossConversation {
  const rawMsgs = safeJsonParse<unknown>(c.thread_messages ?? c.thread_messages_json, [])
  const threadMessages: BossThreadMessage[] = Array.isArray(rawMsgs)
    ? rawMsgs
        .filter((m): m is Record<string, unknown> => Boolean(m && typeof m === 'object'))
        .map((m) => ({
          sender: (m.sender === 'me' || m.sender === 'system' ? m.sender : 'hr') as BossThreadMessage['sender'],
          text: String(m.text ?? ''),
          time: m.time ? String(m.time) : undefined,
          msg_type: m.msg_type ? (String(m.msg_type) as BossThreadMessage['msg_type']) : 'text',
          mid: m.mid ? String(m.mid) : undefined,
          card_buttons: Array.isArray(m.card_buttons) ? m.card_buttons.map(String) : [],
        }))
    : []
  const rawIv = safeJsonParse<BossInterviewDetails>(c.interview_details ?? c.interview_details_json, {})
  const goalStatus = String(c.goal_status ?? 'active') as BossGoalStatus
  return {
    id: (c.id as number | string) ?? '',
    source: c.source ? String(c.source) : undefined, unread: Number(c.unread || 0),
    message_time: Number(c.message_time || 0),
    inbox_stage: String(c.inbox_stage || ''), inbox_detail: String(c.inbox_detail || ''),
    last_checked: Number(c.last_checked || 0), history_complete: c.history_complete === true,
    cost_rmb: Number(c.cost_rmb || 0), salary: String(c.salary || ''), city: String(c.city || ''),
    external_chat_id: String(c.external_chat_id ?? ''),
    application_id: (c.application_id as number | string | null) ?? null,
    company_name: String(c.company_name ?? ''),
    hr_name: String(c.hr_name ?? '').trim() || 'HR',
    job_title: String(c.job_title ?? ''),
    status_enum: String(c.status_enum ?? 'other') as BossConversation['status_enum'],
    last_message_preview: String(c.last_message_preview ?? ''),
    last_message_sender: String(c.last_message_sender ?? 'unknown') as BossConversation['last_message_sender'],
    last_msg_hash: c.last_msg_hash ? String(c.last_msg_hash) : null,
    suggested_reply: String(c.suggested_reply ?? ''),
    needs_attention: Boolean(c.needs_attention),
    resume_sent: c.resume_sent === true,
    resume_request_campaign_id: typeof c.resume_request_campaign_id === 'string' ? c.resume_request_campaign_id : null,
    goal_status: goalStatus,
    goal_status_label: c.goal_status_label ? String(c.goal_status_label) : undefined,
    autopilot_enabled: c.autopilot_enabled === true,
    turn_count: Number(c.turn_count ?? threadMessages.length ?? 0),
    auto_reply_count: Number(c.auto_reply_count ?? 0),
    thread_messages: threadMessages,
    conversation_summary: String(c.conversation_summary ?? ''),
    next_action: String(c.next_action ?? ''),
    handoff_reason: String(c.handoff_reason ?? ''),
    hr_wechat: String(c.hr_wechat ?? ''),
    interview_details: rawIv && typeof rawIv === 'object' ? rawIv : {},
    wechat_exchanged: Boolean(c.wechat_exchanged || goalStatus === 'wechat_exchanged'),
    interview_scheduled: Boolean(c.interview_scheduled || goalStatus === 'interview_scheduled'),
    last_auto_reply_at: c.last_auto_reply_at ? String(c.last_auto_reply_at) : null,
    updated_at: String(c.updated_at ?? new Date().toISOString()),
  }
}

function normalizeBossSyncStatus(raw: Record<string, unknown>): BossSyncStatus {
  const watch = raw.watch_status
  const autoSyncEnabled = raw.auto_sync_enabled === true
  const rawMode = String(raw.reply_mode ?? 'draft_only').trim().toLowerCase()
  const replyMode: BossReplyMode =
    rawMode === 'semi_auto' || rawMode === 'full_auto' ? rawMode : 'draft_only'
  const rawMs = raw.milestones && typeof raw.milestones === 'object'
    ? (raw.milestones as Record<string, unknown>)
    : null
  const milestones: BossMilestonesSummary | undefined = rawMs
    ? {
        total: Number(rawMs.total ?? 0),
        active_following: Number(rawMs.active_following ?? 0),
        needs_human: Number(rawMs.needs_human ?? 0),
        wechat_exchanged: Number(rawMs.wechat_exchanged ?? 0),
        interview_scheduled: Number(rawMs.interview_scheduled ?? 0),
        paused: Number(rawMs.paused ?? 0),
        closed_rejected: Number(rawMs.closed_rejected ?? 0),
        auto_replied_total: Number(rawMs.auto_replied_total ?? 0),
      }
    : undefined

  return {
    sync_scope: raw.sync_scope === 'all' ? 'all' : 'campaign', inbox_authorized: raw.inbox_authorized === true,
    indexed: Number(raw.indexed || 0), scanned: Number(raw.scanned || 0),
    history_loaded: Number(raw.history_loaded || 0), history_partial: Number(raw.history_partial || 0),
    reached_end: raw.reached_end === true, backlog: Number(raw.backlog || 0), unanswered: Number(raw.unanswered || 0),
    attachment_name: String(raw.attachment_name || ''), last_success: Number(raw.last_success || 0),
    fallback_seconds: Number(raw.fallback_seconds || 15), deep_minutes: Number(raw.deep_minutes || 15),
    auto_sync_enabled: autoSyncEnabled,
    watch_status: autoSyncEnabled && (watch === 'waiting' || watch === 'watching' ||
      watch === 'pending' || watch === 'fallback' || watch === 'blocked') ? watch : 'off',
    watch_message: autoSyncEnabled && typeof raw.watch_message === 'string' ? raw.watch_message.trim() : undefined,
    interval_minutes: Number(raw.interval_minutes ?? 0),
    last_synced_at: raw.last_synced_at ? String(raw.last_synced_at) : null,
    next_run_at: raw.next_run_at ? String(raw.next_run_at) : null,
    is_syncing: Boolean(raw.is_syncing),
    last_sync_status: String(raw.last_sync_status ?? 'idle'),
    last_sync_message: String(raw.last_sync_message ?? ''),
    reply_mode: replyMode,
    reply_mode_label: raw.reply_mode_label ? String(raw.reply_mode_label) : undefined,
    auto_send_resume: Boolean(raw.auto_send_resume ?? false),
    auto_exchange_wechat: Boolean(raw.auto_exchange_wechat ?? false),
    auto_schedule_interview: Boolean(raw.auto_schedule_interview ?? false),
    max_auto_turns_per_chat: Number(raw.max_auto_turns_per_chat ?? 8),
    auto_propose_wechat_after_turns: Number(raw.auto_propose_wechat_after_turns ?? 2),
    reply_goal: String(raw.reply_goal ?? 'wechat_or_interview'),
    available_interview_slots: String(raw.available_interview_slots ?? ''),
    internship_duration: String(raw.internship_duration ?? ''),
    earliest_start_date: String(raw.earliest_start_date ?? ''),
    expected_salary: String(raw.expected_salary ?? ''),
    reply_style_notes: String(raw.reply_style_notes ?? ''),
    has_wechat_configured: Boolean(raw.has_wechat_configured ?? false),
    milestones,
  }
}

export const api = {
  async getHealth(): Promise<HealthStatus> {
    const raw = await request<Record<string, unknown>>('/api/health')
    const llm = (raw.llm ?? raw.budget ?? raw.today_llm ?? {}) as Record<string, unknown>
    const ego = (raw.ego_browser ?? raw.browser ?? {}) as Record<string, unknown>
    return {
      status: String(raw.status ?? 'ok'),
      deepseek_configured: Boolean(
        raw.deepseek_configured ?? llm.configured ?? raw.deepseek_ready ?? raw.has_api_key
      ),
      deepseek_model: String(raw.deepseek_model ?? llm.primary_model ?? llm.model ?? 'deepseek-flash'),
      ego_browser_available: Boolean(
        raw.ego_browser_available ?? ego.available ?? raw.ego_available ?? raw.ego_ready
      ),
      ego_detail: raw.ego_detail ? String(raw.ego_detail) : undefined,
      ego_version: raw.ego_version ? String(raw.ego_version) : 'v2.2.1',
      is_off_peak: Boolean(raw.is_off_peak ?? llm.is_off_peak ?? false),
      pricing_period: raw.pricing_period ? String(raw.pricing_period) : undefined,
      today_cost_rmb: Number(raw.today_cost_rmb ?? llm.today_cost_rmb ?? 0),
      reserved_rmb: Number(raw.reserved_rmb ?? llm.reserved_rmb ?? 0),
      daily_budget_rmb: Number(raw.daily_budget_rmb ?? llm.daily_budget_rmb ?? 10),
      cache_hit_rate: Number(raw.cache_hit_rate ?? llm.cache_hit_rate ?? 0),
      pending_hitl_count: Number(raw.pending_hitl_count ?? 0),
      unread_boss_count: Number(raw.unread_boss_count ?? raw.boss_attention_count ?? 0),
      db_counts: (raw.db_counts as HealthStatus['db_counts']) ?? undefined,
    }
  },

  // Conversational Copilot
  async getChatHistory(): Promise<ChatHistoryResponse> {
    const raw = await request<Record<string, unknown>>('/api/chat/history')
    const rawMsgs = unwrapArray<Record<string, unknown>>(raw.messages ?? [])
    return {
      messages: rawMsgs.map(normalizeChatMessage),
      active_campaign: normalizeCampaign(raw.active_campaign),
      has_resume: Boolean(raw.has_resume),
      deepseek_configured: Boolean(raw.deepseek_configured),
    }
  },

  async sendChatMessage(content: string, resumeId?: string | number): Promise<ChatSendResponse> {
    const raw = await request<Record<string, unknown>>('/api/chat/messages', {
      method: 'POST',
      body: JSON.stringify({
        content,
        ...(resumeId != null ? { resume_id: resumeId } : {}),
      }),
    })
    return {
      user_message: normalizeChatMessage((raw.user_message as Record<string, unknown>) ?? {}),
      assistant_message: normalizeChatMessage((raw.assistant_message as Record<string, unknown>) ?? {}),
      reply: String(raw.reply ?? ''),
      updated_strategy: raw.updated_strategy ? normalizeStrategy(raw.updated_strategy) : null,
      active_campaign: normalizeCampaign(raw.active_campaign),
      matched_roles: raw.matched_roles ? normalizeMatchedRoles(raw.matched_roles) : null,
      cua_task:
        raw.cua_task && typeof raw.cua_task === 'object'
          ? normalizeCuTaskPayload(raw.cua_task)
          : null,
      should_launch: Boolean(raw.should_launch),
      launched: Boolean(raw.launched),
      paused: Boolean(raw.paused),
      canvas_focus: (raw.canvas_focus ? String(raw.canvas_focus) : null) as CanvasTab | null,
    }
  },

  async resetChat(): Promise<{ reset: boolean }> {
    return request('/api/chat/reset', { method: 'POST' })
  },

  // Autonomous Mass-Apply Campaigns
  async getActiveCampaign(): Promise<ApplyCampaign | null> {
    const raw = await request<Record<string, unknown>>('/api/campaigns/active')
    return normalizeCampaign(raw.campaign)
  },

  async patchActiveCampaignStrategy(payload: {
    add_role?: string
    remove_role?: string
    add_company?: string
    remove_company?: string
    strategy?: Partial<CampaignStrategy>
  }): Promise<{ updated: boolean; campaign: ApplyCampaign | null }> {
    const raw = await request<Record<string, unknown>>('/api/campaigns/active/strategy', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
    if (raw.updated !== true) throw new Error(String(raw.detail || raw.message || '方案未保存，请重新核对'))
    return {
      updated: Boolean(raw.updated),
      campaign: normalizeCampaign(raw.campaign),
    }
  },

  async launchCampaign(
    id: string,
    confirmation: { dry_run: true } | ({
      dry_run: false; confirmed: true; confirmation_token: string; routine_replies?: boolean
    } & ({ resume_on_request: true; attachment_name: string } | { resume_on_request?: false }))
  ): Promise<{ launched: boolean; campaign: ApplyCampaign | null; canvas_focus: CanvasTab | null }> {
    if (!confirmation.dry_run && (!confirmation.confirmed || !confirmation.confirmation_token)) {
      throw new Error('请重新核对投递方案并授权')
    }
    const raw = await request<Record<string, unknown>>(`/api/campaigns/${encodeURIComponent(id)}/launch`, {
      method: 'POST',
      body: JSON.stringify(confirmation),
    })
    if (raw.launched !== true) throw new Error(String(raw.detail || raw.message || '任务未启动，请检查方案与账号状态'))
    const campaign = normalizeCampaign(raw.campaign)
    if (!campaign || campaign.id !== id || campaign.status !== 'running' ||
        campaign.dry_run !== confirmation.dry_run || campaign.authorized === confirmation.dry_run ||
        (!confirmation.dry_run && (campaign.authorization_status !== 'active' ||
          (confirmation.routine_replies !== undefined && campaign.strategy.auto_reply !== confirmation.routine_replies) ||
          (confirmation.resume_on_request !== undefined && campaign.strategy.auto_send_resume !== confirmation.resume_on_request)))) {
      throw new Error('启动回执与确认内容不一致。请到工作台刷新核对，勿重复启动。')
    }
    return {
      launched: true,
      campaign,
      canvas_focus: (raw.canvas_focus ? String(raw.canvas_focus) : 'home') as CanvasTab | null,
    }
  },

  async pauseCampaign(id: string): Promise<{ paused: boolean; campaign: ApplyCampaign | null }> {
    const raw = await request<Record<string, unknown>>(`/api/campaigns/${encodeURIComponent(id)}/pause`, {
      method: 'POST',
    })
    if (raw.paused !== true) throw new Error(String(raw.detail || raw.message || '未能暂停新增投递'))
    return {
      paused: Boolean(raw.paused),
      campaign: normalizeCampaign(raw.campaign),
    }
  },

  async stopCampaign(id: string): Promise<{ stopped: boolean; campaign: ApplyCampaign | null }> {
    const raw = await request<Record<string, unknown>>(`/api/campaigns/${encodeURIComponent(id)}/stop`, {
      method: 'POST',
    })
    if (raw.stopped !== true) throw new Error(String(raw.detail || raw.message || '任务尚未停止'))
    return { stopped: true, campaign: normalizeCampaign(raw.campaign) }
  },

  async getCampaignQueue(params?: {
    campaignId?: string
    status?: string
  }): Promise<CampaignQueueResponse> {
    const qs = new URLSearchParams()
    qs.set('limit', '500')
    if (params?.campaignId) qs.set('campaign_id', params.campaignId)
    if (params?.status && params.status !== 'all') qs.set('status', params.status)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    const raw = await request<Record<string, unknown>>(`/api/campaigns/queue${suffix}`)
    const sum = (raw.summary ?? {}) as Record<string, unknown>
    const rawItems = unwrapArray<Record<string, unknown>>(raw.items ?? raw)
    const items: CampaignQueueItem[] = rawItems.map((x) => {
      const rawStatus = String(x.status ?? 'discovered').toLowerCase()
      const status: CampaignQueueItem['status'] =
        rawStatus === 'applying' ||
        rawStatus === 'applied' ||
        rawStatus === 'skipped' ||
        rawStatus === 'failed'
          ? rawStatus
          : 'discovered'
      return {
        id: String(x.id ?? ''),
        campaign_id: x.campaign_id ? String(x.campaign_id) : null,
        delivery_stage: normalizeDeliveryStage(x.delivery_stage, status),
        agent_status: x.agent_status === 'queued' || x.agent_status === 'reviewing' ? x.agent_status : null,
        can_request_agent: x.can_request_agent === true && typeof x.updated_at === 'string' && !!x.updated_at,
        match_reason: String(x.match_reason ?? ''),
        attachment_note: String(x.attachment_note ?? '').trim(),
        cost_rmb: typeof x.cost_rmb === 'number' ? x.cost_rmb : null,
        external_chat_id: String(x.external_chat_id ?? ''),
        dry_run: x.dry_run === true,
        company_name: String(x.company_name ?? ''),
        company_size: String(x.company_size ?? ''),
        company_size_label: x.company_size_label ? String(x.company_size_label) : undefined,
        industry: String(x.industry ?? ''),
        job_title: String(x.job_title ?? ''),
        city: String(x.city ?? ''),
        salary_range: String(x.salary_range ?? ''),
        channel: String(x.channel ?? 'boss') as CampaignQueueItem['channel'],
        match_score: Number(x.match_score ?? 0),
        jd_snippet: String(x.jd_snippet ?? ''),
        job_url: String(x.job_url ?? ''),
        status,
        skip_reason: String(x.skip_reason ?? ''),
        updated_at: String(x.updated_at ?? new Date().toISOString()),
      }
    })
    return {
      summary: {
        total: Number(sum.total ?? items.length),
        applying: Number(sum.applying ?? items.filter((i) => i.status === 'applying').length),
        applied: Number(sum.applied ?? items.filter((i) => i.status === 'applied').length),
        skipped: Number(sum.skipped ?? items.filter((i) => i.status === 'skipped').length),
        failed: Number(sum.failed ?? items.filter((i) => i.status === 'failed').length),
      },
      items,
    }
  },

  review(campaign_id: string, view: string, page=1, snapshot='', focus='') {
    const params = new URLSearchParams({ campaign_id, view, page: String(page), snapshot, focus })
    return request<ReviewPage>('/api/campaigns/review?' + params)
  },

  ackPick(id: string, version: number, read: boolean) {
    return request('/api/campaigns/review/' + encodeURIComponent(id) + '/ack?version=' + version + '&read=' + read, {method:'POST'})
  },

  async requestJobAgent({ id, campaign_id, updated_at }: Pick<CampaignQueueItem, 'id' | 'campaign_id' | 'updated_at'>) {
    if (!id || !campaign_id || !updated_at) throw new Error('岗位记录不完整，请刷新后核对。')
    const result = await request<{ task_id: string; queued: boolean; agent_status: 'queued' | 'reviewing' }>(
      `/api/campaigns/queue/${encodeURIComponent(id)}/request-agent`,
      { method: 'POST', body: JSON.stringify({ campaign_id, updated_at }), signal: AbortSignal.timeout(15000) }
    )
    if (result?.queued !== true || result.task_id !== id || !['queued', 'reviewing'].includes(result.agent_status)) {
      throw new Error('未确认任务是否已创建，请刷新进度，勿重复投递。')
    }
    return result
  },

  async retryQueueJob(jobLeadId: string): Promise<Record<string, unknown>> {
    return request<Record<string, unknown>>(
      `/api/campaigns/queue/${encodeURIComponent(jobLeadId)}/retry-apply`,
      { method: 'POST' }
    )
  },

  // Resumes & Market Insights
  async listResumes(): Promise<Resume[]> {
    const raw = await request<unknown>('/api/resumes')
    return unwrapArray<Record<string, unknown>>(raw, 'resumes').map(normalizeResume)
  },

  async uploadResume(
    file: File,
    meta?: { title?: string; target_role?: string }
  ): Promise<ResumeUploadResponse> {
    const form = new FormData()
    form.append('file', file)
    if (meta?.title) form.append('title', meta.title)
    if (meta?.target_role) form.append('target_role', meta.target_role)
    const raw = await request<Record<string, unknown>>('/api/resumes/upload', {
      method: 'POST',
      body: form,
    })
    const base = normalizeResume(raw)
    return {
      ...base,
      insight: raw.insight && typeof raw.insight === 'object'
        ? normalizeInsight(raw.insight as Record<string, unknown>)
        : null,
      campaign: normalizeCampaign(raw.campaign),
      assistant_message:
        raw.assistant_message && typeof raw.assistant_message === 'object'
          ? normalizeChatMessage(raw.assistant_message as Record<string, unknown>)
          : null,
      deepseek_configured:
        raw.deepseek_configured != null ? Boolean(raw.deepseek_configured) : undefined,
      canvas_focus: (raw.canvas_focus ? String(raw.canvas_focus) : 'resume') as CanvasTab | null,
    }
  },

  async deleteResume(id: number | string): Promise<void> {
    await request(`/api/resumes/${id}`, { method: 'DELETE' })
  },

  async setDefaultResume(id: number | string): Promise<Resume> {
    const raw = await request<Record<string, unknown>>(`/api/resumes/${id}/default`, {
      method: 'PATCH',
    })
    return normalizeResume(raw)
  },

  async analyzeResumeMarket(
    id: number | string,
    payload?: { target_role?: string; city?: string }
  ): Promise<MarketInsight> {
    const raw = await request<Record<string, unknown>>(`/api/resumes/${id}/analyze-market`, {
      method: 'POST',
      body: JSON.stringify(payload ?? {}),
    })
    return normalizeInsight(raw)
  },

  async listMarketInsights(): Promise<MarketInsight[]> {
    const raw = await request<unknown>('/api/market-insights')
    return unwrapArray<Record<string, unknown>>(raw, 'insights', 'market_insights').map(
      normalizeInsight
    )
  },

  async updateMatchedRoles(
    insightId: string | number,
    payload: {
      role_id?: string
      role?: string
      selected?: boolean
      selected_ids?: string[]
      matched_roles?: MatchedRole[]
    }
  ): Promise<{ matched_roles: MatchedRole[]; active_campaign: ApplyCampaign | null }> {
    const raw = await request<Record<string, unknown>>(
      `/api/market-insights/${encodeURIComponent(String(insightId))}/matched-roles`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      }
    )
    return {
      matched_roles: normalizeMatchedRoles(raw.matched_roles ?? []),
      active_campaign: normalizeCampaign(raw.active_campaign ?? raw.campaign),
    }
  },

  // Profile & PII Preview
  async getProfile(): Promise<ProfileField[]> {
    const raw = await request<unknown>('/api/profile')
    return unwrapArray<Record<string, unknown>>(raw, 'profile', 'fields', 'entries').map((p) => ({
      key: String(p.key ?? ''),
      label: p.label ? String(p.label) : undefined,
      category: String(p.category ?? 'basic') as ProfileField['category'],
      value: String(p.value ?? ''),
      is_pii: Boolean(p.is_pii),
      pii_placeholder: p.pii_placeholder ? String(p.pii_placeholder) : null,
      masked_value: p.masked_value ? String(p.masked_value) : null,
      updated_at: p.updated_at ? String(p.updated_at) : undefined,
    }))
  },

  async updateProfile(fields: ProfileField[]): Promise<ProfileField[]> {
    const raw = await request<unknown>('/api/profile', {
      method: 'PUT',
      body: JSON.stringify({ items: fields }),
    })
    return unwrapArray<ProfileField>(raw, 'profile', 'fields', 'entries')
  },

  async getPiiPreview(): Promise<PiiPreviewResponse> {
    const raw = await request<Record<string, unknown>>('/api/profile/pii-preview')
    const rawItems = unwrapArray<Record<string, unknown>>(
      raw.items ?? raw.mappings ?? raw.fields ?? []
    )
    const llmObj = raw.sample_llm_payload ?? raw.scrubbed_preview ?? {}
    const localObj = raw.sample_local_masked ?? raw.masked_preview ?? {}
    return {
      items: rawItems.map((i) => ({
        key: String(i.key ?? ''),
        label: i.label ? String(i.label) : undefined,
        placeholder: String(i.placeholder ?? i.pii_placeholder ?? ''),
        masked_local_value: String(i.masked_local_value ?? i.masked_value ?? ''),
        is_pii: Boolean(i.is_pii ?? true),
      })),
      sample_llm_payload:
        typeof llmObj === 'string' ? llmObj : JSON.stringify(llmObj, null, 2),
      sample_local_masked:
        typeof localObj === 'string' ? localObj : JSON.stringify(localObj, null, 2),
      protected_count: Number(raw.protected_count ?? rawItems.length),
    }
  },

  // Applications & Progress Wall
  async listApplications(): Promise<ApplicationItem[]> {
    const raw = await request<unknown>('/api/applications')
    return unwrapArray<Record<string, unknown>>(raw, 'applications').map(normalizeApplication)
  },

  async scanApplication(id: number | string): Promise<unknown> {
    return request(`/api/applications/${id}/scan`, { method: 'POST' })
  },

  async scanAllApplications(): Promise<unknown> {
    return request('/api/applications/scan-all', { method: 'POST' })
  },

  async regenerateWidget(id: number | string): Promise<unknown> {
    return request(`/api/applications/${id}/regenerate-widget`, { method: 'POST' })
  },

  async confirmApplicationSubmit(id: number | string): Promise<unknown> {
    return request(`/api/applications/${id}/submit-confirm`, { method: 'POST' })
  },

  // Boss Chat & Delivery Readiness
  async getBossDeliveryReadiness(refresh = false): Promise<BossDeliveryReadiness> {
    const qs = refresh ? '?refresh=true' : ''
    const raw = await request<Record<string, unknown>>(`/api/boss/delivery-readiness${qs}`)
    const cap = Number(raw.platform_daily_cap ?? 150)
    const used = Number(raw.today_boss_applied ?? 0)
    const limited = raw.platform_limited === true
    return {
      ego_browser_available: Boolean(raw.ego_browser_available),
      ego_detail: String(raw.ego_detail ?? ''),
      ego_executable_path: String(raw.ego_executable_path ?? ''),
      today_boss_applied: used,
      platform_daily_cap: cap,
      account_verified: raw.account_verified === true,
      reserved_today: Number(raw.reserved_today ?? 0),
      platform_limited: limited,
      remaining_today: limited ? 0 : Math.max(0, Math.min(cap - used, Number(raw.remaining_today ?? cap))),
      recommended_initial_limit: Number(raw.recommended_initial_limit ?? 30),
    }
  },

  async listBossConversations(options?: { autoTrigger?: boolean }): Promise<BossConversation[]> {
    const qs = options?.autoTrigger ? '?auto_trigger=true' : ''
    const raw = await request<unknown>(`/api/boss/conversations${qs}`)
    return unwrapArray<Record<string, unknown>>(raw, 'conversations').map(normalizeBossConversation)
  },

  async authorizeInbox(mode: 'auto'|'preview', token: string, attachment: string) {
    const raw = await request<Record<string, unknown>>('/api/boss/inbox/authorize', {
      method: 'POST', body: JSON.stringify({mode, confirmed: true, confirmation_token: token,
        backfill_days: 7, attachment_name: attachment, routine_replies: mode === 'auto'}),
    })
    return normalizeBossSyncStatus(raw)
  },

  inboxHistory(id: string, before?: number) {
    return request<{items: (import('@/types/api').BossThreadMessage & {ordinal:number})[]; has_more:boolean}>(
      '/api/boss/conversations/' + encodeURIComponent(id) + '/messages' + (before == null ? '' : '?before=' + before))
  },

  async getBossSyncStatus(): Promise<BossSyncStatus> {
    const raw = await request<Record<string, unknown>>('/api/boss/sync-status')
    return normalizeBossSyncStatus(raw)
  },

  async updateBossSyncConfig(payload: {
    auto_sync_enabled?: boolean
    interval_minutes?: number
    reply_mode?: BossReplyMode
    auto_send_resume?: boolean
    auto_exchange_wechat?: boolean
    auto_schedule_interview?: boolean
    max_auto_turns_per_chat?: number
    auto_propose_wechat_after_turns?: number
    reply_goal?: string
    available_interview_slots?: string
    internship_duration?: string
    earliest_start_date?: string
    expected_salary?: string
    reply_style_notes?: string
  }): Promise<BossSyncStatus> {
    const raw = await request<Record<string, unknown>>('/api/boss/sync-config', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
    return normalizeBossSyncStatus(raw)
  },

  async scanBossChats(options?: { processPending?: boolean; runAutopilot?: boolean }): Promise<unknown> {
    return request('/api/boss/scan', {
      method: 'POST',
      body: JSON.stringify({
        process_pending: Boolean(options?.processPending),
        run_autopilot: options?.runAutopilot === true,
      }),
    })
  },

  async fetchBossThread(id: number | string): Promise<{
    status: string
    conversation?: BossConversation
    block_reason?: string
  }> {
    const raw = await request<Record<string, unknown>>(`/api/boss/conversations/${id}/fetch-thread`, {
      method: 'POST',
    })
    return {
      status: String(raw.status ?? ''),
      conversation:
        raw.conversation && typeof raw.conversation === 'object'
          ? normalizeBossConversation(raw.conversation as Record<string, unknown>)
          : undefined,
      block_reason: raw.block_reason ? String(raw.block_reason) : undefined,
    }
  },

  async runBossAutoStep(
    id: number | string,
    options?: { execute?: boolean; forceOneStep?: boolean }
  ): Promise<{
    status: string
    executed_actions: string[]
    block_reason?: string
    goal_status?: BossGoalStatus
    conversation?: BossConversation
  }> {
    const raw = await request<Record<string, unknown>>(`/api/boss/conversations/${id}/auto-step`, {
      method: 'POST',
      body: JSON.stringify({
        execute: options?.execute !== false,
        force_one_step: options?.forceOneStep !== false,
      }),
    })
    return {
      status: String(raw.status ?? 'ok'),
      executed_actions: Array.isArray(raw.executed_actions) ? raw.executed_actions.map(String) : [],
      block_reason: raw.block_reason ? String(raw.block_reason) : undefined,
      goal_status: raw.goal_status ? (String(raw.goal_status) as BossGoalStatus) : undefined,
      conversation:
        raw.conversation && typeof raw.conversation === 'object'
          ? normalizeBossConversation(raw.conversation as Record<string, unknown>)
          : undefined,
    }
  },

  async exchangeBossWechat(id: number | string): Promise<{
    sent: boolean
    status?: string
    message?: string
    wechat_exchanged?: boolean
    hr_wechat?: string
    conversation?: BossConversation
  }> {
    const raw = await request<Record<string, unknown>>(`/api/boss/conversations/${id}/exchange-wechat`, {
      method: 'POST',
      body: JSON.stringify({ accept_card_first: true }),
    })
    return {
      sent: Boolean(raw.sent),
      status: raw.status ? String(raw.status) : undefined,
      message: raw.message ? String(raw.message) : undefined,
      wechat_exchanged: Boolean(raw.wechat_exchanged),
      hr_wechat: raw.hr_wechat ? String(raw.hr_wechat) : '',
      conversation:
        raw.conversation && typeof raw.conversation === 'object'
          ? normalizeBossConversation(raw.conversation as Record<string, unknown>)
          : undefined,
    }
  },

  async updateBossConversationAutopilot(
    id: number | string,
    payload: { autopilot_enabled: boolean }
  ): Promise<{ updated: boolean; conversation?: BossConversation }> {
    const raw = await request<Record<string, unknown>>(`/api/boss/conversations/${id}/autopilot`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
    return {
      updated: raw.updated === true,
      conversation:
        raw.conversation && typeof raw.conversation === 'object'
          ? normalizeBossConversation(raw.conversation as Record<string, unknown>)
          : undefined,
    }
  },

  async sendBossResume(
    id: number | string,
    resumeId?: number | string
  ): Promise<{ sent: boolean; status?: string; message?: string }> {
    const raw = await request<Record<string, unknown>>(`/api/boss/conversations/${id}/send-resume`, {
      method: 'POST',
      body: JSON.stringify(resumeId ? { resume_id: resumeId } : {}),
    })
    return {
      sent: Boolean(raw.sent),
      status: raw.status ? String(raw.status) : undefined,
      message: raw.message ? String(raw.message) : undefined,
    }
  },

  async sendBossReply(
    id: number | string,
    replyText: string
  ): Promise<{ sent: boolean; status?: string; message?: string }> {
    const raw = await request<Record<string, unknown>>(`/api/boss/conversations/${id}/send-reply`, {
      method: 'POST',
      body: JSON.stringify({ reply_text: replyText, message: replyText }),
    })
    return {
      sent: Boolean(raw.sent),
      status: raw.status ? String(raw.status) : undefined,
      message: raw.message ? String(raw.message) : undefined,
    }
  },

  // Real-time Ego Lite Agent Browser Control
  async getBrowserControlState(): Promise<AgentBrowserState> {
    const raw = await request<Record<string, unknown>>('/api/agent/browser/state')
    return normalizeBrowserControlState(raw)
  },

  async pauseBrowserControl(): Promise<{ paused: boolean; state: AgentBrowserState }> {
    const raw = await request<Record<string, unknown>>('/api/agent/browser/pause', { method: 'POST' })
    if (raw.paused !== true) throw new Error(String(raw.message || '暂停尚未确认'))
    return {
      paused: Boolean(raw.paused),
      state: normalizeBrowserControlState(raw.state),
    }
  },

  async resumeBrowserControl(
    resumeCampaign = true
  ): Promise<{ resumed: boolean; took_over_browser?: boolean; state: AgentBrowserState }> {
    const raw = await request<Record<string, unknown>>('/api/agent/browser/resume', {
      method: 'POST',
      body: JSON.stringify({ resume_campaign: resumeCampaign }),
    })
    if (raw.resumed !== true) throw new Error(String(raw.message || '恢复尚未确认'))
    return {
      resumed: Boolean(raw.resumed),
      took_over_browser: Boolean(raw.took_over_browser),
      state: normalizeBrowserControlState(raw.state),
    }
  },

  async handoffBrowserControl(): Promise<{
    handed_off: boolean
    handed_off_browser?: boolean
    state: AgentBrowserState
  }> {
    const raw = await request<Record<string, unknown>>('/api/agent/browser/handoff', {
      method: 'POST',
    })
    if (raw.handed_off !== true) throw new Error(String(raw.message || '浏览器接管尚未确认'))
    return {
      handed_off: Boolean(raw.handed_off),
      handed_off_browser: Boolean(raw.handed_off_browser),
      state: normalizeBrowserControlState(raw.state),
    }
  },

  async stopBrowserControl(): Promise<{ stopped: boolean; state: AgentBrowserState }> {
    const raw = await request<Record<string, unknown>>('/api/agent/browser/stop', { method: 'POST' })
    if (raw.stopped !== true) throw new Error(String(raw.message || '停止尚未确认'))
    return {
      stopped: Boolean(raw.stopped),
      state: normalizeBrowserControlState(raw.state),
    }
  },

  async captureBrowserScreenshot(): Promise<{ captured: boolean; state: AgentBrowserState }> {
    const raw = await request<Record<string, unknown>>('/api/agent/browser/screenshot', {
      method: 'POST',
    })
    return {
      captured: Boolean(raw.captured),
      state: normalizeBrowserControlState(raw.state),
    }
  },

  // Autonomous Computer Use Agent (CUA)
  async runCuaTask(payload: {
    goal: string
    start_url?: string
    space_name?: string
    max_steps?: number
    attach_chat_card?: boolean
  }): Promise<{
    started: boolean
    task: CuTaskPayload
    cua_task_id: string
    chat_message?: ChatMessage | null
  }> {
    const raw = await request<Record<string, unknown>>('/api/agent/cua/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
    const taskRaw = (raw.task ?? raw.cua_task ?? raw) as Record<string, unknown>
    const task = normalizeCuTaskPayload(taskRaw)
    const msgRaw = raw.chat_message ?? raw.assistant_message ?? raw.message
    return {
      started: raw.started !== false,
      task,
      cua_task_id: task.cua_task_id || String(raw.cua_task_id ?? raw.task_id ?? ''),
      chat_message:
        msgRaw && typeof msgRaw === 'object'
          ? normalizeChatMessage(msgRaw as Record<string, unknown>)
          : null,
    }
  },

  async getCuaTask(taskId: string): Promise<CuTaskPayload> {
    const raw = await request<Record<string, unknown>>(
      `/api/agent/cua/tasks/${encodeURIComponent(taskId)}`
    )
    return normalizeCuTaskPayload(raw.task ?? raw)
  },

  async stopCuaTask(taskId: string): Promise<{ stopped: boolean; task?: CuTaskPayload }> {
    const raw = await request<Record<string, unknown>>(
      `/api/agent/cua/tasks/${encodeURIComponent(taskId)}/stop`,
      { method: 'POST' }
    )
    return {
      stopped: Boolean(raw.stopped ?? true),
      task: raw.task ? normalizeCuTaskPayload(raw.task) : undefined,
    }
  },

  // HITL Tasks
  async resumeTask(
    id: number | string,
    payload?: { answers?: Record<string, string>; note?: string; confirm_submit?: boolean }
  ): Promise<unknown> {
    return request(`/api/tasks/${id}/resume`, {
      method: 'POST',
      body: JSON.stringify(payload ?? {}),
    })
  },

  async cancelTask(id: number | string): Promise<unknown> {
    return request(`/api/tasks/${id}/cancel`, { method: 'POST' })
  },

  // Analytics & Cost
  async getAnalyticsOverview(): Promise<AnalyticsOverview> {
    const raw = await request<Record<string, unknown>>('/api/analytics/overview')
    const sum = (raw.summary ?? raw) as Record<string, unknown>
    const byIndustryRaw = unwrapArray<Record<string, unknown>>(raw.by_industry ?? [])
    const byCompanyRaw = unwrapArray<Record<string, unknown>>(raw.by_company ?? [])
    const byChannelRaw = unwrapArray<Record<string, unknown>>(raw.by_channel ?? [])
    const funnelRaw = unwrapArray<Record<string, unknown>>(raw.funnel ?? [])
    const dailyCostRaw = unwrapArray<Record<string, unknown>>(
      raw.daily_cost_trend ?? raw.daily_cost ?? []
    )

    const dailyCost = dailyCostRaw.map((x) => ({
      date: String(x.date ?? ''),
      cost_rmb: Number(x.cost_rmb ?? 0),
      cache_hit_rate: Number(x.cache_hit_rate ?? 0),
      calls: x.calls != null ? Number(x.calls) : undefined,
    }))

    const funnel = funnelRaw.map((x) => ({
      stage: String(x.stage ?? ''),
      label: String(x.label ?? x.stage ?? ''),
      count: Number(x.count ?? 0),
      rate: x.rate != null ? Number(x.rate) : undefined,
    }))

    const totalApps = Number(sum.total_applications ?? 0)
    const viewedCount = funnel.find((f) => f.stage === 'viewed')?.count ?? 0
    const computedResponseRate = totalApps > 0 ? viewedCount / totalApps : 0
    const computedTotalCost = dailyCost.reduce((acc, r) => acc + r.cost_rmb, 0)

    return {
      summary: {
        total_applications: totalApps,
        active_interviews: Number(sum.active_interviews ?? 0),
        written_tests: Number(sum.written_tests ?? 0),
        offers: Number(sum.offers ?? 0),
        response_rate: Number(sum.response_rate ?? computedResponseRate),
        today_cost_rmb: Number(sum.today_cost_rmb ?? 0),
        total_cost_rmb: Number(sum.total_cost_rmb ?? computedTotalCost),
        cache_hit_rate: Number(sum.cache_hit_rate ?? 0),
        daily_budget_rmb: Number(sum.daily_budget_rmb ?? 10),
        is_off_peak: Boolean(sum.is_off_peak ?? false),
      },
      by_industry: byIndustryRaw.map((x) => ({
        name: String(x.industry ?? x.name ?? '其他'),
        count: Number(x.total ?? x.count ?? 0),
        interviews: x.interview_count != null ? Number(x.interview_count) : undefined,
        offers: x.offer_count != null ? Number(x.offer_count) : undefined,
      })),
      by_company: byCompanyRaw.map((x) => ({
        name: String(x.company_name ?? x.name ?? '未知'),
        count: Number(x.total ?? x.count ?? 0),
        interviews: x.interview_count != null ? Number(x.interview_count) : undefined,
        offers: x.offer_count != null ? Number(x.offer_count) : undefined,
      })),
      by_channel: byChannelRaw.map((x) => ({
        channel: String(x.channel ?? ''),
        label: String(x.display_name ?? x.label ?? x.channel ?? ''),
        count: Number(x.total ?? x.count ?? 0),
        interviews: x.interview_count != null ? Number(x.interview_count) : undefined,
        offers: x.offer_count != null ? Number(x.offer_count) : undefined,
        coming_soon: Boolean(x.is_v2_placeholder ?? x.coming_soon),
      })),
      funnel,
      daily_cost: dailyCost,
    }
  },

  async listLlmUsage(limit = 40): Promise<LlmUsageRecord[]> {
    const raw = await request<unknown>(`/api/analytics/llm-usage?limit=${limit}`)
    return unwrapArray<Record<string, unknown>>(raw, 'items').map((u) => ({
      id: (u.id as number | string) ?? '',
      task_id: (u.task_id as number | string | null) ?? null,
      model: String(u.model ?? 'deepseek-flash'),
      purpose: String(u.purpose ?? 'general'),
      reasoning_effort: String(u.reasoning_effort ?? 'low'),
      input_cache_hit: Number(u.input_cache_hit ?? 0),
      input_cache_miss: Number(u.input_cache_miss ?? 0),
      output_tokens: Number(u.output_tokens ?? 0),
      is_off_peak: Boolean(u.is_off_peak),
      cost_rmb: Number(u.cost_rmb ?? 0),
      latency_ms: Number(u.latency_ms ?? 0),
      created_at: String(u.created_at ?? new Date().toISOString()),
    }))
  },

  // Settings
  async getSettings(): Promise<AppSettings> {
    const raw = await request<Record<string, unknown>>('/api/settings')
    const data = ((raw.settings as Record<string, unknown>) ?? raw) as Record<string, unknown>
    const toList = (v: unknown): string[] => {
      if (Array.isArray(v)) return v.map(String)
      if (typeof v === 'string' && v.trim()) {
        return v
          .split(/[,，、\n]/)
          .map((s) => s.trim())
          .filter(Boolean)
      }
      return []
    }
    return {
      deepseek_api_key: '',
      deepseek_api_key_masked: data.deepseek_api_key_masked
        ? String(data.deepseek_api_key_masked)
        : undefined,
      deepseek_api_key_set: Boolean(data.deepseek_api_key_set ?? data.deepseek_api_key),
      deepseek_primary_model: String(
        data.deepseek_primary_model ?? data.deepseek_model ?? 'deepseek-flash'
      ),
      deepseek_fallback_model: String(data.deepseek_fallback_model ?? 'deepseek-v4-pro'),
      daily_budget_rmb: Number(data.daily_budget_rmb ?? 10),
      per_task_budget_rmb: Number(data.per_task_budget_rmb ?? 2),
      require_portal_submit_confirm: Boolean(
        data.require_portal_submit_confirm ?? data.portal_submit_confirm ?? false
      ),
      boss_auto_send_resume: Boolean(data.boss_auto_send_resume ?? false),
      boss_auto_sync_enabled: data.boss_auto_sync_enabled !== false,
      boss_reply_mode: (String(data.boss_reply_mode ?? 'draft_only') as BossReplyMode),
      boss_auto_exchange_wechat: Boolean(data.boss_auto_exchange_wechat ?? false),
      boss_auto_schedule_interview: Boolean(data.boss_auto_schedule_interview ?? false),
      boss_max_auto_turns_per_chat: Number(data.boss_max_auto_turns_per_chat ?? 8),
      boss_auto_propose_wechat_after_turns: Number(data.boss_auto_propose_wechat_after_turns ?? 2),
      boss_reply_goal: String(data.boss_reply_goal ?? 'wechat_or_interview'),
      boss_daily_apply_limit: Number(data.boss_daily_apply_limit ?? 30),
      boss_scan_interval_minutes: Number(data.boss_scan_interval_minutes ?? 15),
      portal_scan_interval_minutes: Number(data.portal_scan_interval_minutes ?? 120),
      portal_scan_off_peak_only: Boolean(
        data.portal_scan_off_peak_only ?? data.prefer_off_peak_scan ?? true
      ),
      auto_portal_discovery_enabled: false,
      target_roles: toList(data.target_roles),
      target_cities: toList(data.target_cities),
      target_industries: toList(data.target_industries),
      job_type: String(data.job_type ?? '校招/社招'),
      min_match_score: Number(data.min_match_score ?? 70),
      windows_toast_enabled: Boolean(data.windows_toast_enabled ?? true),
    }
  },

  async updateSettings(settings: Partial<AppSettings>): Promise<AppSettings> {
    const result = await request<{updated?: boolean; detail?: string}>('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(settings),
    })
    if (result?.updated === false) throw new Error(result.detail || '设置未生效')
    return api.getSettings()
  },
}
