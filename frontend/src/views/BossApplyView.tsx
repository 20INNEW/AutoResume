import { useEffect, useState } from 'react'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, FileText, FlaskConical, RefreshCw, Sparkles } from 'lucide-react'
import { create } from 'zustand'
import { api, normalizeStrategy } from '@/api/client'
import { LaunchDialog, launchConfirmation, reviewStrategy, type Review } from '@/components/plan/LaunchDialog'
import { PlanEditor, buildStrategy, editPlan, validationError, type PlanForm } from '@/components/plan/PlanEditor'
import { PlanSummary, missingPreferences, planStatus } from '@/components/plan/PlanSummary'
import { Button, Skeleton } from '@/components/ui/primitives'
import { dailyBudgetFull } from '@/lib/boss'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { ApplyCampaign, BossDeliveryReadiness, Resume } from '@/types/api'

const planKey = ['active-campaign']
const readinessKey = ['boss-delivery-readiness']
const actionKey = ['plan-action']

// Retain unsaved input when the assistant changes tabs, never across browser sessions.
type Edit = { base: string; form: PlanForm }
const useLocalEdit = create<{ edit: Edit | null; attachmentOptIn?: string }>(() => ({ edit: null }))

function revision(plan?: ApplyCampaign | null) {
  if (!plan) return ''
  return JSON.stringify([
    plan.id, plan.resume_id, plan.strategy, plan.confirmation_token, plan.missing_fields,
    plan.status, plan.authorization_status, plan.authorized, plan.dry_run,
  ])
}

function locked(plan?: ApplyCampaign | null) {
  return !!plan && (plan.authorized || plan.authorization_status === 'active' ||
    plan.authorization_status === 'paused' || plan.status === 'running')
}

function linkedResume(resumes: Resume[], plan?: ApplyCampaign | null) {
  if (plan?.resume_id) return resumes.find(r => String(r.id) === plan.resume_id)
  return resumes.find(r => r.is_default) ?? resumes[0]
}

function originalName(resume?: Resume) {
  const name = resume?.file_name
  return name && name === name.trim() && name !== '.' && name !== '..' && !/[\/\\:\0\n\r]/.test(name) ? name : undefined
}

function remainingForPlan(ready: BossDeliveryReadiness, limit: number) {
  return Math.max(0, Math.min(ready.remaining_today, limit - ready.today_boss_applied - ready.reserved_today))
}

function readinessIssue(ready: BossDeliveryReadiness | undefined, trial: boolean, limit?: number) {
  if (!ready) return '暂时无法获取 BOSS 状态，请刷新后再试。'
  if (!ready.ego_browser_available) return '浏览器未连接。请打开 Ego Lite 并登录 BOSS 直聘，再刷新状态。'
  if (!trial && (ready.platform_limited || ready.remaining_today <= 0))
    return '今日可新增额度已用完。仅限制新增，不改变会话授权。'
  if (!trial && ready.account_verified && limit && remainingForPlan(ready, limit) <= 0)
    return '今日已投和预留的岗位数已达到此方案上限。仅限制新增，不改变会话授权。'
  return ''
}

function reviewIssue(review: Review) {
  const { campaign: plan, mode, attachmentName } = review
  const s = reviewStrategy(review)
  if (s.channels.length !== 1 || s.channels[0] !== 'boss') return '只支持 BOSS 直聘，请重新保存计划。'
  if (!plan.resume_id) return '计划尚未关联简历，请先选择简历。'
  const invalid = validationError(s)
  if (invalid) return invalid
  const missing = mode === 'trial' ? missingPreferences(s) : [...new Set([...missingPreferences(s), ...plan.missing_fields])]
  if (missing.length) return '请先补充：' + missing.join('、')
  if (mode !== 'trial' && (!s.preferences_reviewed || !plan.confirmation_token)) return '请返回并重新核对投递偏好。'
  if (mode !== 'trial' && (s.send_resume_on_match || s.auto_send_resume) && !attachmentName)
    return '缺少简历原文件名，请重新上传简历或关闭自动发附件。'
  return ''
}

export function BossApplyView() {
  const queryClient = useQueryClient()
  const setActiveTab = useWorkbenchStore(s => s.setActiveTab)
  const setAssistantOpen = useWorkbenchStore(s => s.setAssistantOpen)
  const setSettingsOpen = useWorkbenchStore(s => s.setSettingsOpen)
  const pushToast = useWorkbenchStore(s => s.pushToast)
  const edit = useLocalEdit(s => s.edit)
  const attachmentOptIn = useLocalEdit(s => s.attachmentOptIn)
  const [review, setReview] = useState<Review | null>(null)
  const [offline, setOffline] = useState(!navigator.onLine)
  useEffect(() => {
    const update = () => setOffline(!navigator.onLine)
    window.addEventListener('offline', update)
    window.addEventListener('online', update)
    return () => {
      window.removeEventListener('offline', update)
      window.removeEventListener('online', update)
    }
  }, [])
  const busy = useIsMutating({ mutationKey: actionKey }) > 0

  const active = useQuery({ queryKey: planKey, queryFn: api.getActiveCampaign, refetchInterval: 8_000 })
  const resumes = useQuery({ queryKey: ['resumes'], queryFn: api.listResumes })
  const insights = useQuery({ queryKey: ['market-insights'], queryFn: api.listMarketInsights })
  const health = useQuery({ queryKey: ['health'], queryFn: api.getHealth, refetchInterval: 15_000 })
  const readiness = useQuery({
    queryKey: readinessKey, queryFn: () => api.getBossDeliveryReadiness(false), refetchInterval: 15_000,
  })
  const plan = active.data
  const resume = linkedResume(resumes.data ?? [], plan)
  const resumeName = resume?.title || resume?.file_name || '未找到关联简历'
  const attachmentName = originalName(resume)
  const version = revision(plan)
  const conflict = !!edit && edit.base !== version
  const form = edit?.form ?? editPlan(plan?.strategy ?? normalizeStrategy({}), attachmentOptIn === version)
  const strategy = buildStrategy(form, false)
  const invalid = validationError(strategy)
  const missing = missingPreferences(strategy)
  const ready = readiness.data
  const missingModel = health.data && !health.data.deepseek_configured
  const connectionIssue = offline ? '网络已断开，请联网后重试。' :
    health.error?.message || readiness.error?.message ||
      (health.isPending || readiness.isPending ? '正在检查模型和浏览器连接…' :
        missingModel ? '请先在设置中配置 DeepSeek。' :
          dailyBudgetFull(health.data) ? '今日 AI 费用与预留额度已达预算，暂不能启动。' : readinessIssue(ready, true))
  const limit = plan && locked(plan) ? plan.strategy.daily_limit : strategy.daily_limit
  const permissions = plan && locked(plan) ? plan.strategy : strategy
  const paused = plan?.authorized && plan.authorization_status === 'paused'
  const canAdjustRequest = paused && !permissions.auto_reply
  const launchIssue = connectionIssue || readinessIssue(ready, false, limit)
  const sendIssue = launchIssue ||
    ((permissions.send_resume_on_match || (permissions.auto_send_resume && !canAdjustRequest)) && !attachmentName
      ? '缺少简历原文件名，请重新上传简历或关闭自动发附件。' : '')

  // Re-read right before saving or authorizing. A chat edit may precede the next WS update.
  async function checkCurrent(expected: string) {
    const latest = await api.getActiveCampaign()
    if (revision(latest) !== expected) {
      queryClient.setQueryData(planKey, latest)
      throw new Error('计划已更新，请核对最新内容后再继续。')
    }
  }

  async function syncPlan(next: ApplyCampaign | null) {
    await queryClient.cancelQueries({ queryKey: planKey })
    if (next) queryClient.setQueryData(planKey, next)
    else void queryClient.invalidateQueries({ queryKey: planKey })
    void queryClient.invalidateQueries({ queryKey: ['chat-history'] })
  }

  const save = useMutation({
    mutationKey: actionKey,
    networkMode: 'always',
    mutationFn: async (mode: 'draft' | 'send' | 'trial') => {
      if (locked(plan) || conflict || !resume) throw new Error('请先核对当前计划和简历。')
      const { min_match_score: _legacyThreshold, ...next } = buildStrategy(form, mode === 'send')
      if (mode === 'trial') next.send_resume_on_match = false
      await checkCurrent(version)
      const { campaign } = await api.patchActiveCampaignStrategy({ strategy: next })
      if (!campaign) throw new Error('没有收到已保存的计划，请刷新后核对。')
      await syncPlan(campaign)
      // If the server adjusted any reviewed fields, do not authorize different terms.
      const changed = (Object.keys(next) as (keyof typeof next)[]).some(
        key => JSON.stringify(campaign.strategy[key]) !== JSON.stringify(next[key])
      )
      useLocalEdit.setState({
        edit: null,
        attachmentOptIn: !changed && next.send_resume_on_match ? revision(campaign) : undefined,
      })
      if (changed) throw new Error('保存结果与填写的条件不一致。已显示服务端方案，请重新核对。')
      if (mode === 'draft') return null
      if (locked(campaign)) throw new Error('该任务已在运行或仍有授权，请先在工作台查看。')
      if (campaign.resume_id !== String(resume.id)) throw new Error('关联简历已变更，请重新核对计划。')
      return { mode, campaign, resume: resumeName, attachmentName }
    },
    onSuccess: result => {
      if (result) setReview(result)
      else pushToast({ level: 'success', title: '草稿已保存，尚未启动' })
    },
    onError: error => pushToast({ level: 'error', title: '请检查投递计划', message: error.message }),
  })

  const launch = useMutation({
    mutationKey: actionKey,
    networkMode: 'always',
    mutationFn: async (snapshot: Review) => {
      const { campaign, mode } = snapshot
      const trial = mode === 'trial'
      const issue = reviewIssue(snapshot)
      if (issue) throw new Error(issue)
      if (!navigator.onLine) throw new Error('网络已断开。请联网后重新确认。')
      const fresh = await api.getBossDeliveryReadiness(!trial)
      queryClient.setQueryData(readinessKey, fresh)
      const unavailable = readinessIssue(fresh, trial, campaign.strategy.daily_limit)
      if (unavailable) throw new Error(unavailable)
      if (!trial && !fresh.account_verified) throw new Error('未核验 BOSS 登录账号，尚未启动。请检查登录和浏览器占用情况。')
      const permissions = reviewStrategy(snapshot)
      if (!trial && (permissions.send_resume_on_match || permissions.auto_send_resume)) {
        const current = await api.listResumes()
        if (snapshot.attachmentName !== originalName(linkedResume(current, campaign))) {
          queryClient.setQueryData(['resumes'], current)
          throw new Error('关联简历已变化，未启动。请重新核对附件。')
        }
      }
      await checkCurrent(revision(campaign))
      return api.launchCampaign(campaign.id, launchConfirmation(snapshot))
    },
    onSuccess: async ({ campaign }, { mode }) => {
      useLocalEdit.setState({ attachmentOptIn: undefined })
      await syncPlan(campaign)
      for (const key of ['campaign-queue', 'boss-delivery-readiness', 'boss-sync-status', 'boss-conversations', 'health'])
        void queryClient.invalidateQueries({ queryKey: [key] })
      setReview(null)
      pushToast({ level: 'success', title: mode === 'trial' ? '已启动只读试跑，不会外发' : '已授权并启动 BOSS 投递' })
      setActiveTab('home')
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: planKey })
      void queryClient.invalidateQueries({ queryKey: readinessKey })
    },
  })

  const refresh = () => {
    void active.refetch()
    void resumes.refetch()
    void health.refetch()
    void readiness.refetch()
  }
  const reset = (keepLocal: boolean) => {
    save.reset()
    useLocalEdit.setState({
      edit: keepLocal ? { base: version, form: { ...form, strategy: { ...form.strategy, send_resume_on_match: false } } } : null,
      attachmentOptIn: undefined,
    })
  }
  const blocked = review && (
    revision(review.campaign) !== version || !resume || String(resume.id) !== review.campaign.resume_id ||
      attachmentName !== review.attachmentName
      ? '计划或简历已更新，请返回重新核对。'
      : reviewIssue(review) || (review.mode === 'trial' ? connectionIssue : launchIssue)
  )
  const roles = insights.data?.find(i => String(i.resume_id) === String(resume?.id))?.matched_roles ?? []
  const loading = active.isPending || resumes.isPending
  const loadError = active.error ?? resumes.error
  const canPrepare = !busy && !conflict && !invalid && !missing.length && !connectionIssue
  const isTrial = plan?.dry_run && plan.status === 'running'

  return (
    <div className="mx-auto max-w-6xl space-y-3 px-4 py-5 text-sm sm:px-6 lg:px-8">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-xl font-semibold tracking-tight">BOSS 投递方案</h1>
          <p className="leading-relaxed text-ink-secondary">DeepSeek 逐岗阅读完整 JD，只与合适的 HR 打招呼，不为凑数放宽条件。</p>
        </div>
        {!locked(plan) && (
          <Button type="button" className="h-9 bg-surface text-sm" onClick={() => setAssistantOpen(true)}>
            <Sparkles className="h-4 w-4 text-accent" /> 和 AI 一起定
          </Button>
        )}
      </header>

      {loadError ? (
        <div role="alert" className="space-y-3 rounded-xl border border-line bg-surface p-5">
          <p>无法读取计划或简历：{loadError.message}</p>
          <Button type="button" onClick={refresh}>重新连接</Button>
        </div>
      ) : loading ? offline ? <p role="alert">{connectionIssue}</p> : <Skeleton className="h-64" /> : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-x-5 gap-y-2 text-[13px] text-ink-secondary">
            <div className="flex min-w-0 items-center gap-2">
              <FileText className="h-4 w-4 shrink-0" />
              <span className="truncate">{resumeName}</span>
              {edit && !locked(plan) && <span className="shrink-0 text-[var(--status-warn)]">尚未保存</span>}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {!readiness.isError && ready && (
                <span className="tabular-nums">
                  {ready.account_verified
                    ? '账号已核验 · 今日已投 ' + ready.today_boss_applied + (invalid ? '' : '，本方案可新增 ' + remainingForPlan(ready, limit))
                    : '账号及剩余额度将在正式启动时核验'}
                </span>
              )}
              <Button type="button" variant="ghost" size="xs" disabled={busy || readiness.isFetching} onClick={refresh}>
                <RefreshCw className="h-3.5 w-3.5" /> 刷新状态
              </Button>
            </div>
          </div>

          {plan && locked(plan) ? (
            <section className="mx-auto max-w-2xl space-y-4 rounded-2xl border border-line bg-surface p-5">
              <h2 className="text-base font-semibold">{planStatus(plan)}</h2>
              <p className="text-ink-secondary">
                {isTrial ? '试跑只读，不会外发。结束或停止后即可调整计划。'
                  : canAdjustRequest ? '点击「核对并恢复新增」可单独调整 HR 索要简历时的发送权限，保留原方案和会话。'
                  : !plan.strategy.auto_reply && plan.status === 'running' ? '如需调整 HR 索要简历时的发送权限，请先在工作台暂停新增，再回到这里核对并恢复。'
                  : '为避免更改已授权的内容，修改前请先到工作台撤销授权。'}
              </p>
              <PlanSummary strategy={plan.strategy} attachmentName={attachmentName} trial={isTrial} />
              {sendIssue && !isTrial && <p className="text-[var(--status-warn)]">{sendIssue}</p>}
              <div className="flex flex-wrap gap-2 border-t border-line pt-4">
                <Button type="button" onClick={() => setActiveTab('home')}>回工作台管理</Button>
                {paused && (
                  <Button type="button" variant="primary" disabled={!!sendIssue || !resume || busy}
                    onClick={() => setReview({ mode: 'resume', campaign: plan, resume: resumeName, attachmentName })}>
                    核对并恢复新增
                  </Button>
                )}
              </div>
            </section>
          ) : !resume ? (
            <section className="space-y-3 rounded-2xl border border-line bg-surface p-6">
              <h2 className="text-base font-semibold">先选一份投递简历</h2>
              <p className="text-ink-secondary">上传简历后，从推荐方向中选岗位，再告诉 AI 想去的城市和薪资要求。</p>
              <Button type="button" variant="primary" onClick={() => setActiveTab('resume')}>前往简历 <ArrowRight className="h-4 w-4" /></Button>
            </section>
          ) : (
            <>
              {conflict && (
                <section role="alert" className="space-y-3 rounded-xl border border-line-strong bg-surface p-4">
                  <p className="font-medium">助手或其他页面更新了计划。下方仍是未保存的编辑，请先选择保留哪一版。</p>
                  {plan && <details><summary className="mb-2 cursor-pointer text-accent">对照最新草稿</summary><PlanSummary strategy={plan.strategy} attachmentName={attachmentName} /></details>}
                  <div className="flex flex-wrap gap-2">
                    <Button type="button" variant="primary" onClick={() => reset(false)}>采用最新草稿</Button>
                    <Button type="button" onClick={() => reset(true)}>保留我的编辑，替换最新草稿</Button>
                  </div>
                </section>
              )}
              <fieldset disabled={busy || conflict} className="min-w-0 disabled:opacity-70">
                <PlanEditor form={form} roles={roles} onChange={next => {
                  save.reset()
                  useLocalEdit.setState({ edit: { base: version, form: next } })
                }} />
              </fieldset>
              <footer className="flex flex-wrap items-center justify-between gap-3 bg-canvas py-3 lg:sticky lg:bottom-0">
                <div className="space-y-1 text-[13px] leading-relaxed text-ink-secondary">
                  {save.error && <p role="alert" className="text-[var(--status-err)]">{save.error.message}</p>}
                  {sendIssue && (
                    <p role="status" className="text-[var(--status-warn)]">
                      {sendIssue} {(missingModel || dailyBudgetFull(health.data)) && <button type="button" className="text-accent" onClick={() => setSettingsOpen(true)}>打开设置</button>}
                    </p>
                  )}
                  {conflict ? <p>请先在上方处理草稿变更。</p> : invalid ? <p role="alert">{invalid}</p> :
                    missing.length ? <p>还需选择：{missing.join('、')}</p> :
                    <p>试跑只查岗评估，也会消耗模型额度。正式外发前还需确认授权。</p>}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button type="button" variant="ghost" disabled={!!invalid || conflict || busy}
                    loading={save.isPending && save.variables === 'draft'} onClick={() => save.mutate('draft')}>保存草稿</Button>
                  <Button type="button" className="h-9 bg-surface" disabled={!canPrepare}
                    loading={save.isPending && save.variables === 'trial'} onClick={() => save.mutate('trial')}>
                    <FlaskConical className="h-4 w-4" />只读试跑
                  </Button>
                  <Button type="button" variant="primary" className="h-9 text-sm" disabled={!canPrepare || !!sendIssue}
                    loading={save.isPending && save.variables === 'send'} onClick={() => save.mutate('send')}>
                    已核对，查看授权 <ArrowRight className="h-4 w-4" />
                  </Button>
                </div>
              </footer>
            </>
          )}
        </>
      )}
      {review && (
        <LaunchDialog review={review} blocked={loadError?.message || blocked || ''} pending={launch.isPending}
          error={launch.error?.message} onConfirm={() => launch.mutate(review)}
          onRoutineChange={routineReplies => { launch.reset(); setReview({ ...review, routineReplies }) }}
          onResumeRequestChange={resumeOnRequest => { launch.reset(); setReview({ ...review, resumeOnRequest }) }}
          onClose={() => { setReview(null); launch.reset() }} />
      )}
    </div>
  )
}
