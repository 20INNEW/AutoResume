import React, { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Building2,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Sparkles,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  Save,
  Trash2,
  Upload,
} from 'lucide-react'
import { api } from '@/api/client'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import {
  Button,
  Input,
  Select,
  Skeleton,
  StatusDot,
  SubtleTag,
  Switch,
} from '@/components/ui/primitives'
import { formatCompanySize, MATCHED_TIER_META, PROFILE_CATEGORY_LABEL } from '@/lib/labels'
import { cn, formatTime } from '@/lib/utils'
import type {
  MarketInsight,
  MatchedRole,
  ProfileCategory,
  ProfileField,
  Resume,
} from '@/types/api'

function renderHighlightedRewrite(text: string): React.ReactNode {
  const parts = text.split(/(\[待补充[:：][^\]]+\])/g)
  return parts.map((part, i) =>
    part.startsWith('[待补充') && part.endsWith(']') ? (
      <span
        key={i}
        className="px-1 py-0.5 rounded bg-[var(--status-warn)]/15 text-[var(--status-warn)] font-medium"
      >
        {part}
      </span>
    ) : (
      <React.Fragment key={i}>{part}</React.Fragment>
    )
  )
}

function buildEducationLine(resume: Resume | null): string {
  const edus = resume?.structured_json?.education
  if (!Array.isArray(edus) || edus.length === 0) return ''
  const top = edus[0]
  if (!top || typeof top !== 'object') return ''
  return [top.school, top.major, top.degree, top.period].filter(Boolean).join(' · ')
}

function resolveStageSalaryCells(
  insight: MarketInsight | null,
  resume: Resume | null
): Array<{ label: string; value: string; hint?: string }> {
  const trend = insight?.trend_summary
  if (!trend) return []

  const roleProbe = `${insight?.target_role || ''} ${trend.target_role || ''} ${resume?.target_role || ''}`
  const isCampus =
    trend.hiring_stage === 'campus' ||
    (trend.hiring_stage !== 'social' &&
      /(应届|校招|实习|秋招|春招|\d{4}届)/.test(roleProbe) &&
      !/(社招|资深|架构师|专家)/.test(roleProbe))

  const bands = trend.salary_bands
  const cells: Array<{ label: string; value: string; hint?: string }> = []

  if (isCampus) {
    let internDaily = bands?.intern_daily?.trim() || ''
    let campusAnnual = bands?.campus_annual?.trim() || ''
    const rawCombined = bands?.junior_or_campus?.trim() || ''
    if ((!internDaily || !campusAnnual) && rawCombined) {
      for (const seg of rawCombined.split(/(?:[·|｜；;]+|\s+\/\s+)/).map((s) => s.trim())) {
        if (!seg) continue
        if (!internDaily && /(实习|\/天|元\/天|日薪)/.test(seg)) {
          internDaily = seg.replace(/^实习\s*[:：]?\s*/, '')
        } else if (!campusAnnual && /(校招|转正|万|k)/i.test(seg)) {
          campusAnnual = seg.replace(/^(校招|转正|应届)\s*[:：]?\s*/, '')
        }
      }
      if (!internDaily && !campusAnnual) {
        campusAnnual = rawCombined
      }
    }
    if (internDaily) cells.push({ label: '实习日薪', value: internDaily })
    if (campusAnnual) cells.push({ label: '校招年包', value: campusAnnual })
  } else {
    if (bands?.mid_level) cells.push({ label: '社招中级', value: bands.mid_level })
    if (bands?.senior) cells.push({ label: '高级 / 资深', value: bands.senior })
  }

  if (trend.demand_level) {
    const rawDemand = trend.demand_level.trim()
    const splitMatch = rawDemand.match(/^([^：:，,。]{2,12})[：:，,]\s*(.+)$/)
    if (splitMatch) {
      cells.push({
        label: '市场活跃度',
        value: splitMatch[1].trim(),
        hint: splitMatch[2].trim(),
      })
    } else {
      cells.push({ label: '市场活跃度', value: rawDemand })
    }
  }
  return cells
}

function mergeResumeRawItems(resume: Resume | null): Array<{
  name: string
  meta: string
  techStack: string[]
  bullets: string[]
}> {
  if (!resume) return []
  const rawExperiences = resume.structured_json?.experiences ?? []
  const rawProjects = resume.structured_json?.projects ?? []
  const byNorm = new Map<
    string,
    { name: string; meta: string; techStack: string[]; bullets: string[] }
  >()
  const norm = (s: string) => s.replace(/[\s·•\-—_:：()（）]+/g, '').toLowerCase()

  const add = (name: string, meta: string, techStack: string[], bullets: string[]) => {
    const cleanName = name.trim()
    if (!cleanName) return
    const k = norm(cleanName)
    const existing = byNorm.get(k)
    const cleanBullets = bullets.map((b) => b.trim()).filter(Boolean)
    const cleanStack = techStack.map((t) => t.trim()).filter(Boolean)
    if (!existing) {
      byNorm.set(k, { name: cleanName, meta, techStack: cleanStack, bullets: cleanBullets })
    } else {
      if (!existing.meta && meta) existing.meta = meta
      for (const t of cleanStack) {
        if (!existing.techStack.includes(t)) existing.techStack.push(t)
      }
      for (const b of cleanBullets) {
        if (!existing.bullets.includes(b)) existing.bullets.push(b)
      }
    }
  }

  for (const e of rawExperiences) {
    add(
      e.company || '',
      [e.role, e.period].filter(Boolean).join(' · '),
      [],
      e.highlights ?? (e.summary ? [e.summary] : [])
    )
  }
  for (const p of rawProjects) {
    const pBullets =
      p.highlights ?? (p.highlight || p.summary ? [p.highlight || p.summary || ''] : [])
    add(
      p.name || '',
      [p.role, p.period].filter(Boolean).join(' · '),
      p.tech_stack ?? [],
      pBullets
    )
  }
  return Array.from(byNorm.values())
}

function scoreBarColor(score: number): string {
  if (score >= 82) return 'bg-[var(--status-ok)]'
  if (score >= 65) return 'bg-accent'
  return 'bg-ink-muted'
}

function scoreTextColor(score: number): string {
  if (score >= 82) return 'text-[var(--status-ok)]'
  if (score >= 65) return 'text-accent'
  return 'text-ink-secondary'
}

export function ResumeDiagnosisView() {
  const queryClient = useQueryClient()
  const pushToast = useWorkbenchStore((s) => s.pushToast)
  const go = useWorkbenchStore(s => s.setActiveTab)
  const settings = useWorkbenchStore(s => s.setSettingsOpen)
  const assistant = useWorkbenchStore(s => s.setAssistantOpen)
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const [dragging, setDragging] = useState(false)
  const [selectedResumeId, setSelectedResumeId] = useState<string | number | null>(null)
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | number | null>(null)
  const [expandedRoleIds, setExpandedRoleIds] = useState<Record<string, boolean>>({})
  const [togglingRoleId, setTogglingRoleId] = useState<string | null>(null)
  const [positionFilter, setPositionFilter] = useState<'all' | 'opening'>('all')
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const [sourcesOpen, setSourcesOpen] = useState(false)
  const [resumeDetailOpen, setResumeDetailOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [draftProfile, setDraftProfile] = useState<ProfileField[]>([])
  const [newKey, setNewKey] = useState('')
  const [newVal, setNewVal] = useState('')
  const [newCat, setNewCat] = useState<ProfileCategory>('custom_qa')
  const [piiTab, setPiiTab] = useState<'table' | 'llm'>('table')
  const [pendingPosKey, setPendingPosKey] = useState<string | null>(null)

  const { data: health } = useQuery({
    queryKey: ['health'],
    queryFn: api.getHealth,
  })
  const { data: resumes = [], isLoading: resumesLoading, error: resumeError } = useQuery({
    queryKey: ['resumes'],
    queryFn: api.listResumes,
  })
  const { data: insights = [] } = useQuery({
    queryKey: ['market-insights'],
    queryFn: api.listMarketInsights,
  })
  const { data: activeCampaign } = useQuery({
    queryKey: ['active-campaign'],
    queryFn: api.getActiveCampaign,
  })
  const locked = activeCampaign?.authorized || activeCampaign?.status === 'running'
  const { data: profile = [] } = useQuery({
    queryKey: ['profile'],
    queryFn: api.getProfile,
    enabled: profileOpen,
  })
  const { data: piiPreview } = useQuery({
    queryKey: ['pii-preview'],
    queryFn: api.getPiiPreview,
    enabled: profileOpen,
  })

  useEffect(() => {
    if (resumes.length > 0 && !resumes.some((r) => String(r.id) === String(selectedResumeId))) {
      const def = resumes.find((r) => r.is_default) ?? resumes[0]
      setSelectedResumeId(def.id)
    }
  }, [resumes, selectedResumeId])

  useEffect(() => {
    if (profile.length > 0) setDraftProfile(profile)
  }, [profile])

  const selectedResume = useMemo(
    () => resumes.find((r) => String(r.id) === String(selectedResumeId)) ?? resumes[0] ?? null,
    [resumes, selectedResumeId]
  )

  const mergedRawItems = useMemo(() => mergeResumeRawItems(selectedResume), [selectedResume])

  const activeInsight = useMemo(() => {
    if (!selectedResume) return insights[0] ?? null
    const exact = insights.find((i) => String(i.resume_id) === String(selectedResume.id))
    if (exact) return exact
    if (resumes.length <= 1) return insights[0] ?? null
    return insights.find((i) => !i.resume_id) ?? null
  }, [insights, resumes.length, selectedResume])

  useEffect(() => {
    setPositionFilter('all')
    setConfirmDeleteId(null)
    setExpandedRoleIds({})
  }, [selectedResumeId])

  const copyText = async (key: string, text: string) => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text)
      } else {
        throw new Error('clipboard_unavailable')
      }
      setCopiedKey(key)
      setTimeout(() => {
        setCopiedKey((curr) => (curr === key ? null : curr))
      }, 1800)
    } catch {
      try {
        const ta = document.createElement('textarea')
        ta.value = text
        ta.style.position = 'fixed'
        ta.style.opacity = '0'
        document.body.appendChild(ta)
        ta.focus()
        ta.select()
        const ok = document.execCommand('copy')
        document.body.removeChild(ta)
        if (!ok) throw new Error('execCommand_failed')
        setCopiedKey(key)
        setTimeout(() => {
          setCopiedKey((curr) => (curr === key ? null : curr))
        }, 1800)
      } catch {
        pushToast({ level: 'error', title: '复制失败', message: '浏览器未授予剪贴板权限' })
      }
    }
  }

  const uploadMutation = useMutation({
    mutationFn: (file: File) => api.uploadResume(file),
    onSuccess: (created) => {
      setSelectedResumeId(created.id)
      queryClient.invalidateQueries({ queryKey: ['resumes'] })
      queryClient.invalidateQueries({ queryKey: ['market-insights'] })
      queryClient.invalidateQueries({ queryKey: ['chat-history'] })
      queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
      queryClient.invalidateQueries({ queryKey: ['health'] })
      pushToast({ level: 'success', title: '简历已上传' })
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '上传失败', message: err.message }),
  })

  const setDefaultMutation = useMutation({
    mutationFn: api.setDefaultResume,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['resumes'] })
      pushToast({ level: 'success', title: '已设为默认投递简历' })
    },
  })

  const deleteMutation = useMutation({
    mutationFn: api.deleteResume,
    onSuccess: () => {
      setSelectedResumeId(null)
      queryClient.invalidateQueries({ queryKey: ['resumes'] })
      queryClient.invalidateQueries({ queryKey: ['chat-history'] })
      queryClient.invalidateQueries({ queryKey: ['health'] })
      pushToast({ level: 'info', title: '已删除该版本简历' })
    },
  })

  const reanalyzeMutation = useMutation({
    mutationFn: () => {
      if (!selectedResume) throw new Error('请先选择简历')
      const cities = activeCampaign?.strategy.target_cities
      const cityArg = cities && cities.length > 0 ? cities.slice(0, 4).join('/') : undefined
      return api.analyzeResumeMarket(selectedResume.id, {
        target_role: selectedResume.target_role || undefined,
        city: cityArg,
      })
    },
    onSuccess: (insight) => {
      queryClient.invalidateQueries({ queryKey: ['market-insights'] })
      queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
      queryClient.invalidateQueries({ queryKey: ['chat-history'] })
      queryClient.invalidateQueries({ queryKey: ['analytics'] })
      queryClient.invalidateQueries({ queryKey: ['llm-usage'] })
      queryClient.invalidateQueries({ queryKey: ['health'] })
      const mode = insight.trend_summary?.analysis_mode
      const fbReason = insight.trend_summary?.fallback_reason
      if (mode === 'pending_ai') {
        pushToast({ level: 'warning', title: '简历待分析', message: insight.trend_summary.pending_reason })
      } else if (mode === 'local_heuristic') {
        pushToast({
          level: 'warning',
          title: '已回退至本地规则诊断',
          message: fbReason || 'DeepSeek 联网诊断未成功，请检查 API Key 或预算上限。',
        })
      } else {
        pushToast({ level: 'success', title: '已刷新匹配岗位方向与诊断报告' })
      }
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '诊断失败', message: err.message }),
  })

  const toggleMatchedRoleMutation = useMutation({
    mutationFn: ({
      insightId,
      role,
    }: {
      insightId: string | number
      role: MatchedRole
    }) =>
      api.updateMatchedRoles(insightId, {
        role_id: role.id,
        selected: !role.selected,
      }),
    onMutate: ({ role }) => {
      setTogglingRoleId(role.id)
    },
    onSuccess: (_, vars) => {
      queryClient.invalidateQueries({ queryKey: ['market-insights'] })
      queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
      queryClient.invalidateQueries({ queryKey: ['chat-history'] })
      pushToast({
        level: 'success',
        title: vars.role.selected ? `已移出草稿：${vars.role.role}` : `已加入草稿：${vars.role.role}`,
      })
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '同步岗位失败', message: err.message }),
    onSettled: () => {
      setTogglingRoleId(null)
    },
  })

  const addTargetMutation = useMutation({
    mutationFn: ({
      add_role,
      add_company,
    }: {
      key: string
      add_role?: string
      add_company?: string
    }) => api.patchActiveCampaignStrategy({ add_role, add_company }),
    onMutate: (vars) => {
      setPendingPosKey(vars.key)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['active-campaign'] })
      queryClient.invalidateQueries({ queryKey: ['chat-history'] })
      pushToast({ level: 'success', title: '已加入投递策略' })
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '更新策略失败', message: err.message }),
    onSettled: () => {
      setPendingPosKey(null)
    },
  })

  const saveProfileMutation = useMutation({
    mutationFn: () => api.updateProfile(draftProfile),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['profile'] })
      queryClient.invalidateQueries({ queryKey: ['pii-preview'] })
      pushToast({ level: 'success', title: '扩展求职档案已保存' })
    },
    onError: (err: Error) => pushToast({ level: 'error', title: '保存失败', message: err.message }),
  })

  const handleFile = (file?: File | null) => {
    if (!file || uploadMutation.isPending) return
    uploadMutation.mutate(file)
  }

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    setDragging(false)
    handleFile(e.dataTransfer.files?.[0])
  }

  if (resumeError) return <p role="alert" className="p-6 text-sm">读取简历失败：{resumeError.message}</p>
  if (resumesLoading) {
    return (
      <div className="max-w-3xl mx-auto px-7 py-10 space-y-4">
        <Skeleton className="h-8 w-56" />
        <Skeleton className="h-44 w-full" />
      </div>
    )
  }

  // COLD-START FIRST SCREEN — Minimalist centered upload (ZERO fake data)
  if (resumes.length === 0) {
    return (
      <div className="min-h-full flex items-center justify-center px-6 py-12">
        <div className="w-full max-w-[440px] space-y-6">
          <div className="space-y-2 text-center">
            <h1 className="text-2xl font-semibold">上传简历</h1>
            <p className="text-sm text-ink-secondary">先看推荐方向，再聊城市、薪资和投递量。上传不会开始投递。</p>
          </div>

          <div
            onDragOver={(e) => {
              e.preventDefault()
              setDragging(true)
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault()
                fileInputRef.current?.click()
              }
            }}
            className={cn(
              'group rounded-2xl border border-dashed px-8 py-12 text-center cursor-pointer transition-all duration-150',
              dragging
                ? 'border-accent bg-accent-soft'
                : 'border-line-strong bg-surface/70 hover:border-ink-muted hover:bg-surface'
            )}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept=".pdf,.docx,.doc,.txt,.md"
              className="hidden"
              onChange={(e) => {
                handleFile(e.target.files?.[0])
                e.target.value = ''
              }}
            />

            <div className="mx-auto w-10 h-10 rounded-xl border border-line bg-canvas flex items-center justify-center text-ink-secondary group-hover:text-ink transition-colors mb-4">
              {uploadMutation.isPending ? (
                <Loader2 className="w-5 h-5 animate-spin text-accent" />
              ) : (
                <Upload className="w-4 h-4" />
              )}
            </div>

            <p className="text-sm font-medium text-ink">
              {uploadMutation.isPending ? '解析中...' : '拖入文件，或点击上传'}
            </p>
            <p className="text-xs text-ink-muted mt-1.5">PDF / DOCX / DOC / TXT / MD</p>
          </div>

          {health && !health.deepseek_configured && (
            <div className="flex items-center justify-between text-sm gap-2 bg-surface rounded-xl p-4 border border-line">
              <span>个性化分析需要先配置 DeepSeek。</span>
              <Button onClick={() => settings(true)}>打开设置</Button>
            </div>
          )}
        </div>
      </div>
    )
  }

  // POST-UPLOAD EDITORIAL DIAGNOSIS VIEW (Top-First Dynamic Matched Roles Hierarchy)
  const trend = activeInsight?.trend_summary
  const matchedRoles = activeInsight?.matched_roles ?? []
  const selectedRolesCount = matchedRoles.filter((r) => r.selected).length
  const recommendedPositions = activeInsight?.recommended_positions ?? []
  const openingCount = recommendedPositions.filter((p) => Boolean(p.url)).length
  const visiblePositions =
    positionFilter === 'opening' && openingCount > 0
      ? recommendedPositions.filter((p) => Boolean(p.url))
      : recommendedPositions
  const projectRewrites = activeInsight?.project_rewrites ?? []
  const verifiedSources = (activeInsight?.sources ?? []).filter(
    (s) => typeof s.url === 'string' && /^https?:\/\//i.test(s.url)
  )
  const modelMetaLabel = trend
    ? trend.analysis_mode === 'pending_ai' ? '待 AI 分析' : trend.analysis_mode === 'local_heuristic'
      ? '本地规则'
      : `${trend.model_version || trend.analysis_mode || '简历分析'}${trend.web_grounded ? ' · 已联网' : ''}`
    : ''
  const educationLine = buildEducationLine(selectedResume)
  const salaryCells = resolveStageSalaryCells(activeInsight, selectedResume)
  const matchedSkills: string[] = (
    trend?.candidate_matched_skills && trend.candidate_matched_skills.length > 0
      ? trend.candidate_matched_skills
      : (trend?.hot_skills ?? []).map((s) => (typeof s === 'string' ? s : s.skill))
  ).slice(0, 8)
  const skillGaps = (trend?.skill_gaps ?? []).slice(0, 5)
  const activeRolesSet = new Set(activeCampaign?.strategy.target_roles ?? [])
  const activeCompaniesSet = new Set(activeCampaign?.strategy.priority_companies ?? [])
  const rawSkills = selectedResume?.structured_json?.skills ?? []

  return (
    <div className="max-w-5xl mx-auto px-4 sm:px-7 py-6 space-y-7">
      {/* Hidden input for additional resume versions */}
      <input
        ref={fileInputRef}
        type="file"
        accept=".pdf,.docx,.doc,.txt,.md"
        className="hidden"
        onChange={(e) => {
          handleFile(e.target.files?.[0])
          e.target.value = ''
        }}
      />

      {/* TOP HERO SECTION: Compact Single Header Row + Immediate AI Matched Roles */}
      <section className="space-y-4">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-[18px] font-semibold tracking-[-0.025em] text-ink break-words">
                {selectedResume?.title || activeInsight?.target_role || '简历诊断'}
              </h1>
              {trend?.hiring_stage_label && (
                <SubtleTag tone="accent">{trend.hiring_stage_label}</SubtleTag>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-ink-muted">
              {educationLine && <span className="text-ink-secondary">{educationLine}</span>}
              {educationLine && modelMetaLabel && <span>·</span>}
              {modelMetaLabel && <span>{modelMetaLabel}</span>}
              {activeInsight?.created_at && (
                <>
                  <span>·</span>
                  <span className="tabular-nums">{formatTime(activeInsight.created_at)}</span>
                </>
              )}
            </div>

            {trend?.analysis_mode === 'pending_ai' && (
              <p className="text-sm text-[var(--status-warn)] break-words">
                {trend.pending_reason || '当前没有有效的 AI 分析结果，请检查模型和预算后重试。'}
                <button className="text-link ml-2" onClick={() => settings(true)}>打开设置</button>
              </p>
            )}
            {trend?.analysis_mode === 'local_heuristic' && trend.fallback_reason && (
              <p className="text-xs text-[var(--status-warn)] break-words">
                回退原因：{trend.fallback_reason}
              </p>
            )}
          </div>

          {trend?.competitiveness_score != null && (
            <div className="text-right shrink-0">
              <div className="inline-flex items-baseline gap-1">
                <span className="text-xs text-ink-muted">竞争力</span>
                <span className="font-mono text-2xl font-semibold text-ink tabular-nums leading-none">
                  {trend.competitiveness_score}
                </span>
                <span className="font-mono text-xs text-ink-muted tabular-nums">/100</span>
              </div>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface p-4">
          {locked ? <>
            <p className="text-sm">当前任务已锁定，停止后可调整投递方向。</p>
            <Button onClick={() => go('home')}>管理任务</Button>
          </> : <>
            <div className="space-y-1">
              <h2 className="text-sm font-semibold">这次想投哪些城市和岗位？</h2>
              <p className="text-[13px] text-ink-secondary">找实习还是全职？薪资底线、HR 活跃度和每天联系几位，也可以一起告诉我。</p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => assistant(true)}><Sparkles size={15} className="text-accent"/>和助手聊</Button>
              <Button variant="primary" disabled={toggleMatchedRoleMutation.isPending || addTargetMutation.isPending}
                onClick={() => go('boss_apply')}>核对投递方案<ChevronRight size={15}/></Button>
            </div>
          </>}
        </div>
        {/* Missing insight CTA */}
        {selectedResume && !activeInsight && (
          <div className="px-5 py-6 rounded-xl border border-line bg-surface flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-1">
              <p className="text-sm font-medium text-ink">尚未生成匹配岗位与诊断报告</p>
              <p className="text-xs text-ink-secondary">
                让 DeepSeek 分析经历、推荐岗位并提供简历建议。
              </p>
            </div>
            <Button
              variant="primary"
              size="sm"
              loading={reanalyzeMutation.isPending}
              onClick={() => reanalyzeMutation.mutate()}
            >
              <RefreshCw className="w-3.5 h-3.5" />
              开始简历诊断
            </Button>
          </div>
        )}

        {/* AI 匹配岗位方向 (6-8 Dynamic Roles with Progress Bars & Expandable Why-Match) */}
        {activeInsight && (
          <div className="space-y-3 pt-1">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <h2 className="text-base font-semibold text-ink">推荐岗位方向</h2>
                {matchedRoles.length > 0 && (
                  <span className="font-mono text-xs text-ink-muted tabular-nums">
                    {matchedRoles.length} 个方向 · 已选 {selectedRolesCount} 个
                  </span>
                )}
              </div>
              <span className="text-xs text-ink-muted">推荐分仅供参考，投递时逐岗判断</span>
            </div>

            {matchedRoles.length === 0 ? (
              <div className="px-4 py-4 rounded-xl border border-line bg-surface flex flex-wrap items-center justify-between gap-3">
                <span className="text-xs text-ink-secondary">当前报告尚未生成细分匹配岗位方向</span>
                <Button
                  variant="secondary"
                  size="xs"
                  loading={reanalyzeMutation.isPending}
                  onClick={() => reanalyzeMutation.mutate()}
                >
                  <RefreshCw className="w-3 h-3" />
                  生成匹配岗位方向
                </Button>
              </div>
            ) : (
              <div className="divide-y divide-line border border-line rounded-xl bg-surface overflow-hidden">
                {matchedRoles.map((roleItem) => {
                  const expanded = Boolean(expandedRoleIds[roleItem.id])
                  const tierMeta = MATCHED_TIER_META[roleItem.tier] ?? MATCHED_TIER_META.adjacent
                  const isToggling = togglingRoleId === roleItem.id

                  return (
                    <div
                      key={roleItem.id}
                      className={cn(
                        'transition-colors',
                        roleItem.selected ? 'bg-surface' : 'bg-surface/60 opacity-85'
                      )}
                    >
                      <div className="px-4 py-3.5 space-y-2.5">
                        {/* Role Header + Tier + Score + Select Toggle */}
                        <div className="flex items-center justify-between gap-3">
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedRoleIds((prev) => ({
                                ...prev,
                                [roleItem.id]: !prev[roleItem.id],
                              }))
                            }
                            aria-expanded={expanded}
                            className="flex-1 min-w-0 flex items-center gap-2 text-left group"
                          >
                            {expanded ? (
                              <ChevronDown className="w-4 h-4 text-ink-muted shrink-0" />
                            ) : (
                              <ChevronRight className="w-4 h-4 text-ink-muted group-hover:text-ink shrink-0" />
                            )}
                            <span className="text-[14px] font-medium text-ink group-hover:text-accent transition-colors truncate">
                              {roleItem.role}
                            </span>
                            <SubtleTag tone={tierMeta.tone} className="hidden sm:inline-flex shrink-0">
                              {tierMeta.label}
                            </SubtleTag>
                          </button>

                          <div className="flex items-center gap-2.5 shrink-0">
                            <span
                              className={cn(
                                'font-mono text-[13px] font-semibold tabular-nums min-w-[38px] text-right',
                                scoreTextColor(roleItem.match_score)
                              )}
                            >
                              {roleItem.match_score}%
                            </span>

                            <Button
                              variant={roleItem.selected ? 'primary' : 'secondary'}
                              size="xs"
                              loading={isToggling}
                              disabled={locked || (toggleMatchedRoleMutation.isPending && !isToggling)}
                              onClick={() =>
                                toggleMatchedRoleMutation.mutate({
                                  insightId: activeInsight.id,
                                  role: roleItem,
                                })
                              }
                            >
                              {roleItem.selected ? (
                                <>
                                  {!isToggling && <Check className="w-3 h-3" />}
                                  <span>已选</span>
                                </>
                              ) : (
                                <>
                                  {!isToggling && <Plus className="w-3 h-3" />}
                                  <span>加入草稿</span>
                                </>
                              )}
                            </Button>
                          </div>
                        </div>

                        {/* Horizontal Match-Score Progress Bar + Expand Cue */}
                        <div className="pl-6 flex items-center gap-3">
                          <div className="flex-1 h-1.5 rounded-full bg-muted overflow-hidden">
                            <div
                              className={cn(
                                'h-full rounded-full transition-[width] duration-300',
                                scoreBarColor(roleItem.match_score)
                              )}
                              style={{ width: `${Math.max(4, Math.min(100, roleItem.match_score))}%` }}
                            />
                          </div>
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedRoleIds((prev) => ({
                                ...prev,
                                [roleItem.id]: !prev[roleItem.id],
                              }))
                            }
                            className="text-xs text-ink-muted hover:text-ink transition-colors shrink-0"
                          >
                            {expanded ? '收起理由' : '为什么匹配'}
                          </button>
                        </div>

                        {/* Expandable Disclosure: Why Match + Highlights + Gaps + Typical Companies */}
                        {expanded && (
                          <div className="ml-6 mt-1 pt-2.5 border-t border-line space-y-2.5">
                            {roleItem.why_match && (
                              <p className="text-[13px] text-ink-secondary leading-[1.68] max-w-[66ch]">
                                {roleItem.why_match}
                              </p>
                            )}

                            {roleItem.matched_highlights.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-xs text-ink-muted mr-1">命中亮点</span>
                                {roleItem.matched_highlights.map((h, i) => (
                                  <SubtleTag key={i} tone="ok">
                                    {h}
                                  </SubtleTag>
                                ))}
                              </div>
                            )}

                            {roleItem.gap_notes.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-xs text-ink-muted mr-1">需注意</span>
                                {roleItem.gap_notes.map((g, i) => (
                                  <SubtleTag key={i} tone="warn">
                                    {g}
                                  </SubtleTag>
                                ))}
                              </div>
                            )}

                            {roleItem.typical_companies && (
                              <div className="flex items-center gap-1.5 text-xs text-ink-secondary">
                                <Building2 className="w-3.5 h-3.5 text-ink-muted shrink-0" />
                                <span>典型企业：{roleItem.typical_companies}</span>
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        )}
      </section>

      {/* SECTION 2: Stage Benchmark Strip + Core Capabilities & Gaps */}
      {activeInsight && trend && (
        <section className="pt-6 border-t border-line space-y-4">
          {(trend.market_summary || trend.overview) && (
            <p className="text-[13px] text-ink-secondary leading-[1.7] max-w-[68ch]">
              {trend.market_summary || trend.overview}
            </p>
          )}

          {salaryCells.length > 0 && (
            <div
              className={cn(
                'grid grid-cols-1 border border-line rounded-xl divide-y sm:divide-y-0 sm:divide-x divide-line bg-surface',
                salaryCells.length === 2
                  ? 'sm:grid-cols-2'
                  : salaryCells.length >= 3
                    ? 'sm:grid-cols-3'
                    : 'sm:grid-cols-1'
              )}
            >
              {salaryCells.map((cell) => (
                <div key={cell.label} className="px-4 py-3 min-w-0">
                  <p className="text-xs text-ink-muted">{cell.label}</p>
                  <p
                    className="text-[13.5px] leading-snug font-medium text-ink tabular-nums mt-0.5 truncate"
                    title={cell.hint ? `${cell.value}：${cell.hint}` : cell.value}
                  >
                    {cell.value}
                  </p>
                  {cell.hint && (
                    <p className="text-xs text-ink-muted truncate mt-0.5" title={cell.hint}>
                      {cell.hint}
                    </p>
                  )}
                </div>
              ))}
            </div>
          )}

          {(matchedSkills.length > 0 || skillGaps.length > 0) && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-0.5">
              {matchedSkills.length > 0 && (
                <div className="min-w-0 space-y-2">
                  <p className="text-xs font-medium text-ink">已命中核心能力</p>
                  <div className="flex flex-wrap gap-1.5">
                    {matchedSkills.map((sk, idx) => (
                      <SubtleTag key={idx} tone="ok">
                        {sk}
                      </SubtleTag>
                    ))}
                  </div>
                </div>
              )}

              {skillGaps.length > 0 && (
                <div className="min-w-0 space-y-2">
                  <p className="text-xs font-medium text-ink">待补齐短板</p>
                  <div className="flex flex-wrap gap-1.5">
                    {skillGaps.map((gap, idx) => (
                      <SubtleTag key={idx} tone="warn">
                        {gap}
                      </SubtleTag>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {/* SECTION 3A: Broadened Reference Open Positions */}
      {activeInsight && (
        <section className="pt-6 border-t border-line space-y-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-medium text-ink">参考在招岗位</h2>
              {recommendedPositions.length > 0 && (
                <span className="font-mono text-xs text-ink-muted tabular-nums">
                  {visiblePositions.length}
                </span>
              )}
            </div>

            {openingCount > 0 && openingCount < recommendedPositions.length && (
              <div className="inline-flex items-center gap-1 p-0.5 rounded-lg border border-line bg-surface">
                <button
                  type="button"
                  onClick={() => setPositionFilter('all')}
                  className={cn(
                    'px-2.5 h-6 rounded-md text-xs transition-colors',
                    positionFilter === 'all'
                      ? 'bg-muted text-ink font-medium'
                      : 'text-ink-muted hover:text-ink'
                  )}
                >
                  全部 ({recommendedPositions.length})
                </button>
                <button
                  type="button"
                  onClick={() => setPositionFilter('opening')}
                  className={cn(
                    'px-2.5 h-6 rounded-md text-xs transition-colors',
                    positionFilter === 'opening'
                      ? 'bg-muted text-ink font-medium'
                      : 'text-ink-muted hover:text-ink'
                  )}
                >
                  官网直达 ({openingCount})
                </button>
              </div>
            )}
          </div>

          {visiblePositions.length === 0 ? (
            <div className="px-4 py-4 rounded-xl border border-line bg-surface flex items-center justify-between gap-3">
              <span className="text-xs text-ink-secondary">当前报告尚未生成参考在招岗位</span>
              <Button
                variant="secondary"
                size="xs"
                loading={reanalyzeMutation.isPending}
                onClick={() => reanalyzeMutation.mutate()}
              >
                <RefreshCw className="w-3 h-3" />
                联网匹配岗位
              </Button>
            </div>
          ) : (
            <div className="divide-y divide-line border border-line rounded-xl bg-surface">
              {visiblePositions.map((pos, idx) => {
                const rowKey = `${pos.title}-${pos.company || idx}`
                const alreadyAdded =
                  activeRolesSet.has(pos.title) &&
                  (!pos.company || activeCompaniesSet.has(pos.company))
                const isRowPending = pendingPosKey === rowKey
                const scoreVal = pos.match_score ?? null
                const sizeLabel = formatCompanySize(pos.company_size)

                return (
                  <div key={rowKey} className="px-4 py-3.5 space-y-2">
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          {pos.company && (
                            <span className="text-xs font-medium text-ink-secondary shrink-0">
                              {pos.company}
                            </span>
                          )}
                          {sizeLabel && <SubtleTag>{sizeLabel}</SubtleTag>}
                          {pos.url ? (
                            <a
                              href={pos.url}
                              target="_blank"
                              rel="noreferrer"
                              className="text-[13.5px] font-medium text-ink hover:text-accent transition-colors inline-flex items-center gap-1 break-words max-w-full"
                            >
                              <span className="break-words">{pos.title}</span>
                              <ExternalLink className="w-3 h-3 shrink-0 text-ink-muted" />
                            </a>
                          ) : (
                            <p className="text-[13.5px] font-medium text-ink break-words">
                              {pos.title}
                            </p>
                          )}
                          <SubtleTag
                            tone={
                              pos.url
                                ? pos.url_kind === 'list'
                                  ? 'accent'
                                  : 'ok'
                                : 'neutral'
                            }
                          >
                            {pos.url
                              ? pos.url_kind === 'list'
                                ? '招聘列表'
                                : '官网直达'
                              : '方向参考'}
                          </SubtleTag>
                        </div>

                        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-ink-muted tabular-nums">
                          {pos.city && <span>{pos.city}</span>}
                          {pos.city && pos.salary_range && <span>·</span>}
                          {pos.salary_range && (
                            <span className="text-ink-secondary font-medium">
                              {pos.salary_range}
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-2 shrink-0">
                        {scoreVal != null && (
                          <span
                            className={cn(
                              'font-mono text-xs font-semibold tabular-nums',
                              scoreTextColor(scoreVal)
                            )}
                          >
                            {scoreVal}%
                          </span>
                        )}
                        {pos.url && (
                          <a
                            href={pos.url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 h-7 px-2.5 rounded-md border border-line text-xs font-medium text-ink-secondary hover:text-ink hover:bg-surface-hover transition-colors whitespace-nowrap"
                          >
                            <span>直达</span>
                            <ExternalLink className="w-3 h-3" />
                          </a>
                        )}
                        <Button
                          variant={alreadyAdded ? 'ghost' : 'secondary'}
                          size="xs"
                          loading={isRowPending}
                          disabled={locked || alreadyAdded || (addTargetMutation.isPending && !isRowPending)}
                          onClick={() =>
                            addTargetMutation.mutate({
                              key: rowKey,
                              add_role: pos.title,
                              add_company: pos.company || undefined,
                            })
                          }
                        >
                          {alreadyAdded ? (
                            <>
                              <Check className="w-3 h-3" />
                              已加入
                            </>
                          ) : (
                            <>
                              {!isRowPending && <Plus className="w-3 h-3" />}
                              加入策略
                            </>
                          )}
                        </Button>
                      </div>
                    </div>

                    {pos.reason && (
                      <p className="text-xs text-ink-secondary leading-[1.68] max-w-[68ch]">
                        {pos.reason}
                      </p>
                    )}

                    {pos.matched_skills && pos.matched_skills.length > 0 && (
                      <div className="flex flex-wrap gap-1.5 pt-0.5">
                        {pos.matched_skills.slice(0, 4).map((sk, sIdx) => (
                          <SubtleTag key={sIdx}>{sk}</SubtleTag>
                        ))}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </section>
      )}

      {/* SECTION 3B: Concrete Per-Project Before/After Rewrite Comparisons */}
      {activeInsight && (
        <section className="pt-6 border-t border-line space-y-3.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-medium text-ink">原简历项目改写对照</h2>
            {projectRewrites.length > 0 && (
              <span className="font-mono text-xs text-ink-muted tabular-nums">
                {projectRewrites.length} 个项目
              </span>
            )}
          </div>

          {projectRewrites.length === 0 ? (
            <div className="px-4 py-4 rounded-xl border border-line bg-surface flex flex-wrap items-center justify-between gap-3">
              <span className="text-xs text-ink-secondary">
                {mergedRawItems.length === 0
                  ? '该简历暂未解析出独立项目条目，补充项目描述后可生成改写对照'
                  : '当前诊断尚未生成基于简历真实项目的逐条改写对照'}
              </span>
              {mergedRawItems.length > 0 && (
                <Button
                  variant="secondary"
                  size="xs"
                  loading={reanalyzeMutation.isPending}
                  onClick={() => reanalyzeMutation.mutate()}
                >
                  <RefreshCw className="w-3 h-3" />
                  生成项目改写对照
                </Button>
              )}
            </div>
          ) : (
            <div className="space-y-4">
              {projectRewrites.map((proj, pIdx) => {
                const copyAllKey = `proj-all-${pIdx}`
                const allAfterText = proj.comparisons.map((c) => `- ${c.after}`).join('\n')
                return (
                  <article
                    key={`${proj.project_name}-${pIdx}`}
                    className="rounded-xl border border-line bg-surface overflow-hidden"
                  >
                    <div className="px-4 py-3 border-b border-line space-y-1.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2 min-w-0">
                          <h3 className="text-[13.5px] font-semibold text-ink break-words">
                            {proj.project_name}
                          </h3>
                          {proj.role_period && (
                            <span className="text-xs text-ink-muted">{proj.role_period}</span>
                          )}
                        </div>

                        <div className="flex items-center gap-1.5 shrink-0">
                          {proj.focus_tags?.slice(0, 3).map((tag, tIdx) => (
                            <SubtleTag key={tIdx} tone="accent">
                              {tag}
                            </SubtleTag>
                          ))}
                          <Button
                            variant="ghost"
                            size="xs"
                            onClick={() => copyText(copyAllKey, allAfterText)}
                          >
                            {copiedKey === copyAllKey ? (
                              <>
                                <Check className="w-3 h-3 text-[var(--status-ok)]" />
                                已复制
                              </>
                            ) : (
                              <>
                                <Copy className="w-3 h-3" />
                                复制全部
                              </>
                            )}
                          </Button>
                        </div>
                      </div>

                      {proj.diagnosis && (
                        <p className="text-xs text-ink-secondary leading-[1.65]">
                          {proj.diagnosis}
                        </p>
                      )}
                    </div>

                    <div className="divide-y divide-line">
                      {proj.comparisons.map((comp, cIdx) => {
                        const itemCopyKey = `proj-${pIdx}-comp-${cIdx}`
                        return (
                          <div key={cIdx} className="px-4 py-3.5 space-y-2.5">
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-xs font-medium text-ink">
                                {comp.aspect || `要点 ${cIdx + 1}`}
                              </span>
                              <button
                                type="button"
                                onClick={() => copyText(itemCopyKey, comp.after)}
                                className="inline-flex items-center gap-1 px-2 h-6 rounded-md text-xs text-ink-secondary hover:text-ink hover:bg-muted transition-colors"
                              >
                                {copiedKey === itemCopyKey ? (
                                  <>
                                    <Check className="w-3 h-3 text-[var(--status-ok)]" />
                                    <span className="text-[var(--status-ok)]">已复制</span>
                                  </>
                                ) : (
                                  <>
                                    <Copy className="w-3 h-3" />
                                    <span>复制改写</span>
                                  </>
                                )}
                              </button>
                            </div>

                            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                              <div className="rounded-lg border border-line bg-muted/60 px-3 py-2.5 space-y-1">
                                <p className="text-xs font-medium text-ink-muted">改写前 · 原简历</p>
                                <p className="text-xs text-ink-secondary leading-[1.68] break-words">
                                  {comp.before}
                                </p>
                              </div>

                              <div className="rounded-lg border border-line-strong border-l-2 border-l-[var(--status-ok)] bg-canvas px-3 py-2.5 space-y-1">
                                <p className="text-xs font-medium text-[var(--status-ok)]">
                                  改写后 · 建议替换
                                </p>
                                <p className="text-xs text-ink leading-[1.68] break-words">
                                  {renderHighlightedRewrite(comp.after)}
                                </p>
                              </div>
                            </div>

                            {comp.why && (
                              <p className="text-xs text-ink-muted leading-[1.6]">
                                优化点：{comp.why}
                              </p>
                            )}
                          </div>
                        )
                      })}
                    </div>
                  </article>
                )
              })}
            </div>
          )}
        </section>
      )}

      {/* Global Suggestions + Collapsible Web Sources */}
      {activeInsight && activeInsight.resume_suggestions.length > 0 && (
        <section className="pt-6 border-t border-line space-y-3">
          <h2 className="text-sm font-medium text-ink">整体优化要点</h2>

          <div className="divide-y divide-line border border-line rounded-xl bg-surface">
            {activeInsight.resume_suggestions.slice(0, 4).map((item, idx) => {
              const title = item.title || item.area || item.category || `建议 ${idx + 1}`
              const body = item.detail || item.suggestion || ''
              const prio = (item.priority || '').toLowerCase()
              const isHigh = prio === 'high' || prio.includes('高')
              return (
                <div key={idx} className="px-4 py-3 space-y-1">
                  <div className="flex items-center justify-between gap-3">
                    <p className="text-[13px] font-medium text-ink">{title}</p>
                    {item.priority && (
                      <span
                        className={cn(
                          'text-xs shrink-0',
                          isHigh ? 'text-[var(--status-warn)]' : 'text-ink-muted'
                        )}
                      >
                        {prio === 'high' ? '高优' : prio === 'medium' ? '建议' : item.priority}
                      </span>
                    )}
                  </div>
                  {body && (
                    <p className="text-xs text-ink-secondary leading-[1.66] max-w-[68ch]">{body}</p>
                  )}
                </div>
              )
            })}
          </div>

          {verifiedSources.length > 0 && (
            <div className="pt-0.5">
              <button
                type="button"
                onClick={() => setSourcesOpen((v) => !v)}
                className="inline-flex items-center gap-1.5 text-xs text-ink-muted hover:text-ink transition-colors"
              >
                {sourcesOpen ? (
                  <ChevronDown className="w-3.5 h-3.5" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5" />
                )}
                <span>联网来源 ({verifiedSources.length})</span>
              </button>
              {sourcesOpen && (
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1.5 text-xs">
                  {verifiedSources.map((src, idx) => (
                    <a
                      key={idx}
                      href={src.url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-ink-secondary hover:text-ink transition-colors max-w-[260px]"
                      title={src.title || src.url}
                    >
                      <span className="truncate">{src.title || src.url}</span>
                      <ExternalLink className="w-2.5 h-2.5 shrink-0" />
                    </a>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {/* BOTTOM SECONDARY MANAGEMENT STRIP (De-emphasized at page bottom) */}
      <footer className="pt-6 border-t border-line space-y-5">
        {/* Version Switcher + Reanalyze + Delete */}
        <div className="rounded-xl border border-line bg-surface/60 px-4 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-1.5 min-w-0">
            <span className="text-xs text-ink-muted mr-1">简历版本</span>
            {resumes.map((r) => {
              const active = String(r.id) === String(selectedResume?.id)
              return (
                <button
                  key={r.id}
                  type="button"
                  onClick={() => setSelectedResumeId(r.id)}
                  className={cn(
                    'px-2.5 h-7 rounded-md text-xs font-medium border transition-colors inline-flex items-center gap-1.5',
                    active
                      ? 'bg-canvas border-line-strong text-ink'
                      : 'border-transparent text-ink-secondary hover:text-ink hover:bg-muted'
                  )}
                >
                  {r.is_default && <StatusDot tone="ok" />}
                  <span className="truncate max-w-[160px]">{r.title}</span>
                </button>
              )
            })}
            <button
              type="button"
              disabled={locked || uploadMutation.isPending}
              onClick={() => fileInputRef.current?.click()}
              className="px-2.5 h-7 rounded-md text-xs text-ink-secondary hover:text-ink hover:bg-muted transition-colors inline-flex items-center gap-1"
            >
              {uploadMutation.isPending ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <Plus className="w-3 h-3" />
              )}
              <span>新版本</span>
            </button>
          </div>

          {selectedResume && (
            <div className="flex items-center gap-1.5 shrink-0">
              {!selectedResume.is_default && (
                <Button
                  variant="ghost"
                  size="xs"
                  loading={setDefaultMutation.isPending}
                  disabled={locked}
                  onClick={() => setDefaultMutation.mutate(selectedResume.id)}
                >
                  <Check className="w-3 h-3" />
                  设为默认
                </Button>
              )}
              <Button
                variant="secondary"
                size="xs"
                loading={reanalyzeMutation.isPending}
                disabled={locked}
                onClick={() => reanalyzeMutation.mutate()}
              >
                <RefreshCw className="w-3 h-3" />
                重新诊断
              </Button>
              {confirmDeleteId === selectedResume.id ? (
                <div className="inline-flex items-center gap-1">
                  <Button
                    variant="danger"
                    size="xs"
                    loading={deleteMutation.isPending}
                    disabled={locked}
                    onClick={() => {
                      setConfirmDeleteId(null)
                      deleteMutation.mutate(selectedResume.id)
                    }}
                  >
                    确认删除
                  </Button>
                  <Button variant="ghost" size="xs" onClick={() => setConfirmDeleteId(null)}>
                    取消
                  </Button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => setConfirmDeleteId(selectedResume.id)}
                  className="p-1.5 rounded-md text-ink-muted hover:text-[var(--status-err)] hover:bg-muted transition-colors"
                  title="删除此版本简历"
                  aria-label="删除简历"
                  disabled={locked}
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          )}
        </div>

        {/* Collapsible Parsed Resume Raw Structure */}
        {selectedResume && (
          <div>
            <button
              type="button"
              onClick={() => setResumeDetailOpen((v) => !v)}
              className="w-full flex items-center justify-between py-1 text-left group"
            >
              <div className="flex items-center gap-2">
                {resumeDetailOpen ? (
                  <ChevronDown className="w-4 h-4 text-ink-muted" />
                ) : (
                  <ChevronRight className="w-4 h-4 text-ink-muted" />
                )}
                <span className="text-sm font-medium text-ink">简历原文结构</span>
                <span className="text-xs text-ink-muted">
                  {mergedRawItems.length} 段经历 / 项目 · {rawSkills.length} 项技能
                </span>
              </div>
            </button>

            {resumeDetailOpen && (
              <div className="mt-4 space-y-4">
                {selectedResume.structured_json.summary && (
                  <p className="text-xs text-ink-secondary leading-[1.7] max-w-[68ch]">
                    {selectedResume.structured_json.summary}
                  </p>
                )}

                {mergedRawItems.length > 0 && (
                  <div className="space-y-2.5">
                    {mergedRawItems.map((item, idx) => (
                      <div
                        key={idx}
                        className="px-3.5 py-3 rounded-lg border border-line bg-surface space-y-1.5"
                      >
                        <div className="flex flex-wrap items-baseline justify-between gap-2">
                          <p className="text-xs font-medium text-ink">{item.name}</p>
                          {item.meta && <span className="text-xs text-ink-muted">{item.meta}</span>}
                        </div>
                        {item.techStack.length > 0 && (
                          <div className="flex flex-wrap gap-1 pt-0.5">
                            {item.techStack.map((t, tIdx) => (
                              <SubtleTag key={tIdx}>{t}</SubtleTag>
                            ))}
                          </div>
                        )}
                        {item.bullets.length > 0 && (
                          <ul className="space-y-1 list-disc list-inside text-xs text-ink-secondary leading-relaxed">
                            {item.bullets.map((b, bIdx) => (
                              <li key={bIdx} className="break-words">
                                {b}
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {rawSkills.length > 0 && (
                  <div className="space-y-1.5">
                    <p className="text-xs text-ink-muted">解析出的全部技能词 ({rawSkills.length})</p>
                    <div className="flex flex-wrap gap-1.5">
                      {rawSkills.map((s, i) => (
                        <SubtleTag key={i}>{s}</SubtleTag>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* Collapsible Extended Candidate Profile & Local PII Scrubbing Preview */}
        <div className="pt-4 border-t border-line">
          <button
            type="button"
            onClick={() => setProfileOpen((v) => !v)}
            className="w-full flex items-center justify-between py-1 text-left group"
          >
            <div className="flex items-center gap-2">
              {profileOpen ? (
                <ChevronDown className="w-4 h-4 text-ink-muted" />
              ) : (
                <ChevronRight className="w-4 h-4 text-ink-muted" />
              )}
              <span className="text-sm font-medium text-ink">求职档案与脱敏</span>
            </div>
          </button>

          {profileOpen && (
            <div className="mt-4 space-y-5">
              <div className="rounded-xl border border-line bg-surface overflow-hidden">
                <div className="px-4 py-2.5 border-b border-line flex items-center justify-between">
                  <span className="text-xs font-medium text-ink">求职档案</span>
                  <Button
                    variant="primary"
                    size="xs"
                    loading={saveProfileMutation.isPending}
                    onClick={() => saveProfileMutation.mutate()}
                  >
                    <Save className="w-3 h-3" />
                    保存
                  </Button>
                </div>

                <div className="px-4 py-1.5 border-b border-line grid grid-cols-12 gap-2.5 text-xs text-ink-muted">
                  <span className="col-span-4">字段</span>
                  <span className="col-span-6">内容</span>
                  <span className="col-span-2 text-right">脱敏</span>
                </div>

                <div className="divide-y divide-line max-h-72 overflow-y-auto">
                  {draftProfile.map((field) => (
                    <div
                      key={field.key}
                      className="px-4 py-2 grid grid-cols-12 items-center gap-2.5 text-xs"
                    >
                      <div className="col-span-4 min-w-0">
                        <div className="flex items-center gap-1.5">
                          <span className="text-ink truncate">{field.label || field.key}</span>
                          {field.is_pii && (
                            <Lock className="w-3 h-3 text-[var(--status-ok)] shrink-0" />
                          )}
                        </div>
                        <span className="text-xs text-ink-muted">
                          {PROFILE_CATEGORY_LABEL[field.category] || field.category}
                        </span>
                      </div>
                      <div className="col-span-6">
                        <Input
                          value={field.value}
                          placeholder={`填写 ${field.label || field.key}`}
                          onChange={(e) => {
                            const v = e.target.value
                            setDraftProfile((prev) =>
                              prev.map((item) =>
                                item.key === field.key ? { ...item, value: v } : item
                              )
                            )
                          }}
                        />
                      </div>
                      <div className="col-span-2 flex items-center justify-end">
                        <Switch
                          checked={field.is_pii}
                          ariaLabel={`${field.label || field.key} 脱敏`}
                          onCheckedChange={(checked) =>
                            setDraftProfile((prev) =>
                              prev.map((item) =>
                                item.key === field.key ? { ...item, is_pii: checked } : item
                              )
                            )
                          }
                        />
                      </div>
                    </div>
                  ))}
                </div>

                <div className="px-4 py-2.5 border-t border-line grid grid-cols-12 gap-2 items-center">
                  <Input
                    className="col-span-3"
                    placeholder="新增字段名"
                    value={newKey}
                    onChange={(e) => setNewKey(e.target.value)}
                  />
                  <Input
                    className="col-span-5"
                    placeholder="标准回答内容"
                    value={newVal}
                    onChange={(e) => setNewVal(e.target.value)}
                  />
                  <Select
                    className="col-span-2"
                    value={newCat}
                    onChange={(e) => setNewCat(e.target.value as ProfileCategory)}
                  >
                    <option value="custom_qa">问答</option>
                    <option value="education">教育</option>
                    <option value="preference">意向</option>
                    <option value="basic">基础</option>
                  </Select>
                  <Button
                    className="col-span-2"
                    variant="secondary"
                    size="xs"
                    onClick={() => {
                      const k = newKey.trim()
                      if (!k) return
                      setDraftProfile((prev) => [
                        ...prev,
                        { key: k, label: k, category: newCat, value: newVal.trim(), is_pii: false },
                      ])
                      setNewKey('')
                      setNewVal('')
                    }}
                  >
                    添加
                  </Button>
                </div>
              </div>

              <div className="rounded-xl border border-line bg-surface overflow-hidden">
                <div className="px-4 py-2.5 border-b border-line flex items-center justify-between">
                  <span className="text-xs font-medium text-ink">
                    脱敏映射（{piiPreview?.protected_count ?? 0}）
                  </span>
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => setPiiTab('table')}
                      className={cn(
                        'px-2 py-0.5 rounded text-xs',
                        piiTab === 'table' ? 'bg-muted text-ink' : 'text-ink-muted hover:text-ink'
                      )}
                    >
                      占位符
                    </button>
                    <button
                      type="button"
                      onClick={() => setPiiTab('llm')}
                      className={cn(
                        'px-2 py-0.5 rounded text-xs',
                        piiTab === 'llm' ? 'bg-muted text-ink' : 'text-ink-muted hover:text-ink'
                      )}
                    >
                      JSON
                    </button>
                  </div>
                </div>

                {piiTab === 'table' ? (
                  <div className="divide-y divide-line text-xs">
                    {(piiPreview?.items ?? []).length === 0 ? (
                      <p className="px-4 py-6 text-center text-ink-muted">暂无脱敏字段</p>
                    ) : (
                      piiPreview?.items.map((item, i) => (
                        <div key={i} className="px-4 py-2 flex items-center justify-between gap-4">
                          <span className="text-ink-secondary">{item.label || item.key}</span>
                          <code className="font-mono text-xs text-accent">{item.placeholder}</code>
                          <span className="font-mono text-xs text-ink-muted">
                            {item.masked_local_value || '—'}
                          </span>
                        </div>
                      ))
                    )}
                  </div>
                ) : (
                  <pre className="p-4 text-xs font-mono text-ink-secondary overflow-x-auto max-h-56 leading-relaxed">
                    {piiPreview?.sample_llm_payload || '{}'}
                  </pre>
                )}
              </div>
            </div>
          )}
        </div>
      </footer>
    </div>
  )
}
