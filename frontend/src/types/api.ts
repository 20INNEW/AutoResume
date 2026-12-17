export type ThemeMode = 'dark' | 'light'

export type CanvasTab = 'home' | 'resume' | 'boss_apply' | 'review' | 'progress' | 'boss' | 'analytics'

export interface HealthStatus {
  status: string
  deepseek_configured: boolean
  deepseek_model?: string
  ego_browser_available: boolean
  ego_detail?: string
  ego_version?: string
  is_off_peak: boolean
  pricing_period?: string
  today_cost_rmb: number
  reserved_rmb: number
  daily_budget_rmb: number
  cache_hit_rate: number
  pending_hitl_count?: number
  unread_boss_count?: number
  db_counts?: {
    resumes?: number
    jobs?: number
    applications?: number
    conversations?: number
  }
}

export type HrActiveFilter = 'all' | 'online' | 'today' | '3days' | 'week' | 'month'

export type BossGreetingMode = 'custom_only' | 'boss_default' | 'auto'

export interface CampaignStrategy {
  target_roles: string[]
  target_cities: string[]
  excluded_cities: string[]
  target_industries: string[]
  recruitment_types: string[]
  experience_levels: string[]
  degree_requirements: string[]
  salary_min_k: number | null
  salary_min_daily: number | null
  min_match_score: number
  allow_negotiable_salary: boolean
  company_sizes: string[]
  prefer_small_mid_first: boolean
  excluded_keywords: string[]
  priority_companies: string[]
  channels: Array<'boss' | 'portal'>
  daily_limit: number
  auto_submit_portal: boolean
  hr_active_filter: HrActiveFilter
  boss_greeting_mode: BossGreetingMode
  fill_quota: boolean
  repeat_daily: boolean
  auto_reply: boolean
  auto_send_resume: boolean
  send_resume_on_match: boolean
  preferences_reviewed: boolean
}

export interface BossDeliveryReadiness {
  ego_browser_available: boolean
  ego_detail: string
  ego_executable_path: string
  today_boss_applied: number
  platform_daily_cap: number
  recommended_initial_limit: number
  remaining_today: number
  platform_limited: boolean
  account_verified: boolean
  reserved_today: number
}

export type CampaignStatus = 'draft' | 'running' | 'paused' | 'completed' | 'failed'

export interface ApplyCampaign {
  id: string
  authorized: boolean
  dry_run: boolean
  authorization_status: 'none' | 'active' | 'paused' | 'stopped'
  confirmation_token: string
  missing_fields: string[]
  resume_id: string | null
  status: CampaignStatus
  strategy: CampaignStrategy
  discovered_count: number
  applied_count: number
  skipped_count: number
  failed_count: number
  summary_log: string
  created_at: string
  updated_at: string
}

export type ChatCardType =
  | 'resume_analysis'
  | 'campaign_plan'
  | 'hitl_request'
  | 'campaign_status'
  | 'cu_task'
  | null

export type CuTaskStatus = 'running' | 'completed' | 'handed_off' | 'stopped' | 'failed'

export interface CuTaskStep {
  index: number
  tool?: string
  label: string
  status: 'running' | 'ok' | 'done' | 'handed_off' | 'stopped' | 'error' | 'failed' | 'warning'
  detail?: string
  url?: string
  screenshot_url?: string | null
  timestamp?: string
}

export interface CuTaskPayload {
  cua_task_id: string
  goal: string
  status: CuTaskStatus
  start_url?: string | null
  space_name?: string | null
  space_id?: number | null
  step_count?: number
  max_steps?: number
  steps: CuTaskStep[]
  summary?: string
  final_screenshot_url?: string | null
  cost_rmb?: number
  hitl_reason?: string | null
  error?: string | null
  created_at?: string
  updated_at?: string
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  card_type: ChatCardType
  card_payload: Record<string, unknown> | null
  created_at: string
}

export interface ChatHistoryResponse {
  messages: ChatMessage[]
  active_campaign: ApplyCampaign | null
  has_resume: boolean
  deepseek_configured: boolean
}

export interface ChatSendResponse {
  user_message: ChatMessage
  assistant_message: ChatMessage
  reply: string
  updated_strategy: CampaignStrategy | null
  active_campaign: ApplyCampaign | null
  matched_roles?: MatchedRole[] | null
  cua_task?: CuTaskPayload | null
  should_launch: boolean
  launched: boolean
  paused?: boolean
  canvas_focus: CanvasTab | null
}

export interface ResumeStructured {
  name?: string
  summary?: string
  target_role?: string
  experience_years?: string | number
  years_of_experience?: string | number
  skills?: string[]
  education?: Array<{
    school?: string
    degree?: string
    major?: string
    period?: string
    gpa?: string
  }>
  experiences?: Array<{
    company?: string
    role?: string
    period?: string
    highlights?: string[]
    summary?: string
  }>
  projects?: Array<{
    name?: string
    role?: string
    period?: string
    tech_stack?: string[]
    highlight?: string
    highlights?: string[]
    summary?: string
  }>
  [key: string]: unknown
}

export interface Resume {
  id: number | string
  title: string
  target_role: string
  file_path: string
  file_name?: string
  raw_text?: string
  structured_json: ResumeStructured
  is_default: boolean
  created_at: string
}

export interface ResumeUploadResponse extends Resume {
  insight?: MarketInsight | null
  campaign?: ApplyCampaign | null
  assistant_message?: ChatMessage | null
  deepseek_configured?: boolean
  canvas_focus?: CanvasTab | null
}

export interface HotSkillItem {
  skill: string
  trend?: string
  priority?: string
}

export type BrowserControlStatus = 'idle' | 'controlling' | 'paused' | 'handed_off' | 'stopping'

export interface BrowserActionLogItem {
  id: string
  timestamp: string
  site: string
  url: string
  action: string
  tier?: string | null
  status: 'running' | 'ok' | 'no_change' | 'paused' | 'handed_off' | 'error' | 'stopped'
  detail?: string
  duration_ms?: number | null
}

export interface AgentBrowserState {
  status: BrowserControlStatus
  is_active: boolean
  space_id: number | null
  space_name: string
  page_label: string
  current_site: string
  current_url: string
  current_action: string
  tier: string | null
  campaign_id: string | null
  task_id: string | null
  hitl_reason: string | null
  started_at: string | null
  updated_at: string | null
  latest_screenshot_url: string | null
  latest_screenshot_at: string | null
  action_stream: BrowserActionLogItem[]
  can_pause: boolean
  can_resume: boolean
  can_handoff: boolean
  can_stop: boolean
}

export interface ProjectRewriteComparison {
  aspect: string
  before: string
  after: string
  why?: string
}

export interface ProjectRewriteItem {
  project_name: string
  role_period?: string
  diagnosis?: string
  focus_tags?: string[]
  comparisons: ProjectRewriteComparison[]
}

export type MatchedRoleTier = 'core' | 'adjacent' | 'stretch'

export interface MatchedRole {
  id: string
  role: string
  match_score: number
  tier: MatchedRoleTier
  selected: boolean
  why_match: string
  matched_highlights: string[]
  gap_notes: string[]
  typical_companies: string
}

export interface RecommendedPosition {
  title: string
  company?: string
  company_size?: string
  city?: string
  salary_range?: string
  match_score?: number
  matched_skills?: string[]
  reason?: string
  url?: string
  url_kind?: 'detail' | 'list' | ''
  source_title?: string
  kind?: 'opening' | 'direction'
}

export interface MarketInsight {
  id: number | string
  resume_id: number | string | null
  target_role: string
  city: string
  trend_summary: {
    overview?: string
    market_summary?: string
    hiring_stage?: 'campus' | 'social'
    hiring_stage_label?: string
    demand_level?: string
    competitiveness_score?: number
    salary_range?: string
    salary_bands?: {
      intern_daily?: string
      campus_annual?: string
      junior_or_campus?: string
      mid_level?: string
      senior?: string
    }
    hot_skills?: Array<string | HotSkillItem>
    candidate_matched_skills?: string[]
    skill_gaps?: string[]
    matched_roles?: MatchedRole[]
    recommended_positions?: RecommendedPosition[]
    project_rewrites?: ProjectRewriteItem[]
    competition_level?: string
    hiring_pulse?: string
    analysis_mode?: string
    model_version?: string
    web_grounded?: boolean
    web_search_count?: number
    fallback_reason?: string
    pending_reason?: string
    [key: string]: unknown
  }
  matched_roles: MatchedRole[]
  recommended_positions: RecommendedPosition[]
  project_rewrites: ProjectRewriteItem[]
  resume_suggestions: Array<{
    category?: string
    area?: string
    priority?: string
    title?: string
    detail?: string
    suggestion?: string
    impact?: string
  }>
  sources: Array<{
    title?: string
    url?: string
    snippet?: string
  }>
  created_at: string
}

export type ProfileCategory = 'basic' | 'education' | 'preference' | 'custom_qa'

export interface ProfileField {
  key: string
  label?: string
  category: ProfileCategory
  value: string
  is_pii: boolean
  pii_placeholder?: string | null
  masked_value?: string | null
  updated_at?: string
}

export interface PiiPreviewItem {
  key: string
  label?: string
  placeholder: string
  masked_local_value: string
  is_pii: boolean
}

export interface PiiPreviewResponse {
  items: PiiPreviewItem[]
  sample_llm_payload: string
  sample_local_masked: string
  protected_count: number
}

export type JobChannel = 'boss' | 'portal' | 'liepin' | 'zhilian'

export type ApplicationStage =
  | 'applied'
  | 'viewed'
  | 'screening'
  | 'written_test'
  | 'interview_1'
  | 'interview_2'
  | 'hr_interview'
  | 'offer'
  | 'rejected'

export interface ProgressStep {
  key?: string
  label: string
  status: 'completed' | 'current' | 'pending' | 'failed' | 'rejected' | 'skipped'
  timestamp?: string
  detail?: string
}

export interface ProgressTrack {
  name?: string
  title?: string
  subtitle?: string
  status?: string
  badge?: string
  steps: ProgressStep[]
  chips?: string[]
}

export interface ProgressData {
  is_complex_layout?: boolean
  layout_label?: string
  layout_reason?: string
  current_stage?: string
  stage_normalized?: string
  stage_raw_label?: string
  stage_label?: string
  updated_at?: string
  summary?: string
  next_action?: string
  steps?: ProgressStep[]
  stages?: ProgressStep[]
  tracks?: ProgressTrack[]
  assessments?: Array<{ name: string; status: string; score?: string; deadline?: string }>
  metadata?: Record<string, unknown>
  [key: string]: unknown
}

export interface ApplicationItem {
  id: number | string
  job_lead_id?: number | string | null
  channel: JobChannel
  company_name: string
  company_domain: string
  industry: string
  job_title: string
  city?: string
  salary_range?: string
  portal_url: string
  progress_url: string
  resume_id?: number | string | null
  stage_normalized: ApplicationStage
  stage_label?: string
  stage_raw_label: string
  progress_data: ProgressData
  render_mode: 'schema' | 'sandbox_html'
  widget_html?: string | null
  template_version?: number
  last_dom_hash?: string | null
  applied_at: string
  last_scanned_at?: string | null
  updated_at: string
  needs_submit_confirm?: boolean
  match_score?: number | null
  company_size?: string
}

export type QueueItemStatus = 'applying' | 'applied' | 'skipped' | 'failed' | 'discovered'
export type DeliveryStage = 'pending_review' | 'skipped' | 'opened' | 'greeted' | 'resume_sent' | 'uncertain' | 'failed'

export interface CampaignQueueItem {
  id: string
  delivery_stage: DeliveryStage
  agent_status?: 'queued' | 'reviewing' | null
  can_request_agent?: boolean
  match_reason: string
  attachment_note: string
  cost_rmb: number | null
  external_chat_id: string
  dry_run: boolean
  campaign_id?: string | null
  company_name: string
  company_size: string
  company_size_label?: string
  industry: string
  job_title: string
  city: string
  salary_range: string
  channel: JobChannel
  match_score: number
  jd_snippet: string
  job_url: string
  status: QueueItemStatus
  skip_reason: string
  updated_at: string
}

export interface ReviewItem extends CampaignQueueItem {
  task_id?: string
  state?: 'queued' | 'reviewing' | 'sending' | 'uncertain' | 'success' | 'failed'
  version: number
  body: string
  reason: string
  receipt: 'read' | 'delivered' | 'sent' | ''
  unread: boolean
  requested_at: string
  changed_at: string
}
export interface ReviewPage {
  items: ReviewItem[]
  snapshot: string
  total: number
  unread: number
  new_count: number
}

export interface CampaignQueueSummary {
  total: number
  applying: number
  applied: number
  skipped: number
  failed: number
}

export interface CampaignQueueResponse {
  summary: CampaignQueueSummary
  items: CampaignQueueItem[]
}

export type BossReplyMode = 'draft_only' | 'semi_auto' | 'full_auto'

export type BossGoalStatus =
  | 'active'
  | 'resume_requested'
  | 'screening_qa'
  | 'wechat_requested'
  | 'interview_scheduling'
  | 'wechat_exchanged'
  | 'interview_scheduled'
  | 'needs_human'
  | 'closed_rejected'
  | 'paused_by_user'

export interface BossMilestonesSummary {
  total: number
  active_following: number
  needs_human: number
  wechat_exchanged: number
  interview_scheduled: number
  paused: number
  closed_rejected: number
  auto_replied_total: number
}

export interface BossSyncStatus {
  sync_scope?: 'all'|'campaign'
  inbox_authorized?: boolean
  indexed?: number
  scanned?: number
  history_loaded?: number
  history_partial?: number
  reached_end?: boolean
  backlog?: number
  unanswered?: number
  attachment_name?: string
  last_success?: number
  fallback_seconds?: number
  deep_minutes?: number
  auto_sync_enabled: boolean
  watch_status: 'off' | 'waiting' | 'watching' | 'pending' | 'fallback' | 'blocked'
  watch_message?: string
  interval_minutes: number
  last_synced_at: string | null
  next_run_at: string | null
  is_syncing: boolean
  last_sync_status: string
  last_sync_message: string
  reply_mode: BossReplyMode
  reply_mode_label?: string
  auto_send_resume: boolean
  auto_exchange_wechat: boolean
  auto_schedule_interview: boolean
  max_auto_turns_per_chat: number
  auto_propose_wechat_after_turns: number
  reply_goal: string
  available_interview_slots: string
  internship_duration: string
  earliest_start_date: string
  expected_salary: string
  reply_style_notes: string
  has_wechat_configured: boolean
  milestones?: BossMilestonesSummary
}

export type BossChatStatus =
  | 'interview_invite'
  | 'written_test'
  | 'asking_resume'
  | 'follow_up'
  | 'read'
  | 'sent'
  | 'rejected'
  | 'other'

export interface BossThreadMessage {
  sender: 'hr' | 'me' | 'system'
  text: string
  time?: string
  msg_type?:
    | 'text'
    | 'greeting'
    | 'resume_sent'
    | 'resume_request'
    | 'wechat_request'
    | 'wechat_exchanged'
    | 'interview_card'
    | 'system_card'
  mid?: string
  card_buttons?: string[]
}

export interface BossInterviewDetails {
  confirmed?: boolean
  time?: string
  format?: string
  platform?: string
  meeting_link?: string
  round?: string
  notes?: string
}

export interface BossConversation {
  source?: string
  unread?: number
  message_time?: number
  inbox_stage?: string
  inbox_detail?: string
  last_checked?: number
  history_complete?: boolean
  cost_rmb?: number
  salary?: string
  city?: string
  id: number | string
  external_chat_id: string
  application_id?: number | string | null
  company_name: string
  hr_name: string
  job_title: string
  status_enum: BossChatStatus
  last_message_preview: string
  last_message_sender?: 'hr' | 'me' | 'system' | 'unknown'
  last_msg_hash?: string | null
  suggested_reply: string
  needs_attention: boolean
  resume_sent?: boolean
  resume_request_campaign_id?: string | null
  goal_status: BossGoalStatus
  goal_status_label?: string
  autopilot_enabled: boolean
  turn_count: number
  auto_reply_count: number
  thread_messages: BossThreadMessage[]
  conversation_summary: string
  next_action: string
  handoff_reason: string
  hr_wechat: string
  interview_details: BossInterviewDetails
  wechat_exchanged: boolean
  interview_scheduled: boolean
  last_auto_reply_at?: string | null
  updated_at: string
}

export interface MissingFieldPrompt {
  key: string
  label: string
  category?: ProfileCategory
  placeholder?: string
  required?: boolean
  is_pii?: boolean
  hint?: string
}

export interface AnalyticsOverview {
  summary: {
    total_applications: number
    active_interviews: number
    written_tests: number
    offers: number
    response_rate: number
    today_cost_rmb: number
    total_cost_rmb: number
    cache_hit_rate: number
    daily_budget_rmb: number
    is_off_peak: boolean
  }
  by_industry: Array<{ name: string; count: number; interviews?: number; offers?: number }>
  by_company: Array<{ name: string; count: number; interviews?: number; offers?: number }>
  by_channel: Array<{
    channel: string
    label: string
    count: number
    interviews?: number
    offers?: number
    coming_soon?: boolean
  }>
  funnel: Array<{ stage: string; label: string; count: number; rate?: number }>
  daily_cost: Array<{
    date: string
    cost_rmb: number
    cache_hit_rate: number
    calls?: number
  }>
}

export interface LlmUsageRecord {
  id: number | string
  task_id?: number | string | null
  model: string
  purpose: string
  reasoning_effort: string
  input_cache_hit: number
  input_cache_miss: number
  output_tokens: number
  is_off_peak: boolean
  cost_rmb: number
  latency_ms: number
  created_at: string
}

export interface AppSettings {
  deepseek_api_key: string
  deepseek_api_key_masked?: string
  deepseek_api_key_set?: boolean
  deepseek_primary_model: string
  deepseek_fallback_model?: string
  daily_budget_rmb: number
  per_task_budget_rmb: number
  require_portal_submit_confirm: boolean
  boss_auto_send_resume: boolean
  boss_auto_sync_enabled?: boolean
  boss_reply_mode?: BossReplyMode
  boss_auto_exchange_wechat?: boolean
  boss_auto_schedule_interview?: boolean
  boss_max_auto_turns_per_chat?: number
  boss_auto_propose_wechat_after_turns?: number
  boss_reply_goal?: string
  boss_daily_apply_limit: number
  boss_scan_interval_minutes: number
  portal_scan_interval_minutes: number
  portal_scan_off_peak_only: boolean
  auto_portal_discovery_enabled: boolean
  target_roles: string[]
  target_cities: string[]
  target_industries: string[]
  job_type: string
  min_match_score: number
  windows_toast_enabled: boolean
}

export interface WsEventMessage {
  id: string
  type: string
  level: 'info' | 'success' | 'warning' | 'error'
  title: string
  message: string
  timestamp: string
  data?: Record<string, unknown>
}
