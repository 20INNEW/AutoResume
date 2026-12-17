import { useEffect, useRef } from 'react'
import { X } from 'lucide-react'
import { Button } from '@/components/ui/primitives'
import { PlanSummary } from './PlanSummary'
import type { ApplyCampaign } from '@/types/api'

export interface Review {
  campaign: ApplyCampaign
  mode: 'trial' | 'send' | 'resume'
  resume: string
  attachmentName?: string
  resumeOnRequest?: boolean
  routineReplies?: boolean
}

// The confirmation token and stale-plan check must still refer to the original snapshot.
export function reviewStrategy({ campaign, resumeOnRequest, routineReplies }: Review) {
  return { ...campaign.strategy, auto_reply: routineReplies ?? campaign.strategy.auto_reply, auto_send_resume: resumeOnRequest ?? campaign.strategy.auto_send_resume }
}

export function launchConfirmation(review: Review) {
  if (review.mode === 'trial') return { dry_run: true } as const
  const s = reviewStrategy(review)
  const terms = { dry_run: false, confirmed: true, confirmation_token: review.campaign.confirmation_token,
    ...(s.auto_reply || review.routineReplies !== undefined ? { routine_replies: s.auto_reply } : {}) } as const
  if (s.auto_send_resume) {
    if (!review.attachmentName) throw new Error('未核实简历原文件名，无法授权按需发送。')
    return { ...terms, resume_on_request: true, attachment_name: review.attachmentName } as const
  }
  if (!s.auto_send_resume && review.campaign.strategy.auto_send_resume)
    return { ...terms, resume_on_request: false } as const
  return terms
}

export function LaunchDialog({ review, blocked, error, pending, onResumeRequestChange, onRoutineChange, onClose, onConfirm }: {
  review: Review
  blocked: string
  error?: string
  pending: boolean
  onRoutineChange: (enabled: boolean) => void
  onResumeRequestChange: (enabled: boolean) => void
  onClose: () => void
  onConfirm: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])

  const trial = review.mode === 'trial'
  const resume = review.mode === 'resume'
  const strategy = reviewStrategy(review)
  const proactive = !trial && strategy.send_resume_on_match
  return (
    <dialog
      ref={dialog}
      aria-labelledby="launch-heading"
      onCancel={e => {
        e.preventDefault()
        if (!pending) onClose()
      }}
      className="fixed inset-0 m-auto w-[min(92vw,33rem)] max-w-none rounded-2xl border border-line bg-surface p-0 text-ink shadow-xl backdrop:bg-black/40"
    >
      <div className="flex max-h-[90dvh] flex-col text-sm">
        <div className="flex items-center justify-between gap-3 border-b border-line px-5 py-4">
          <h2 id="launch-heading" className="text-lg font-semibold">
            {trial ? '只读试跑' : resume ? '恢复 BOSS 新增投递' : '确认 BOSS 投递授权'}
          </h2>
          <Button type="button" variant="ghost" aria-label="关闭" disabled={pending} onClick={onClose}>
            <X className="h-4 w-4" />
          </Button>
        </div>
        <div className="min-h-0 space-y-4 overflow-y-auto p-5">
          <p className="rounded-xl bg-accent-soft px-4 py-3 leading-relaxed">
            {trial
              ? '只查找岗位、阅读 JD 并记录判断。不打招呼、不回复、不发简历。试跑也会消耗 DeepSeek 额度。'
              : '将使用当前登录的 BOSS 直聘账号。DeepSeek 逐岗读 JD，向合适的 HR 发送定制招呼，会消耗模型和平台额度。'}
          </p>
          {resume && <label className="flex items-center gap-3 px-4 py-3 border border-line rounded-xl">
            <input className="size-4 accent-[var(--accent)]" type="checkbox" checked={strategy.auto_reply}
              disabled={pending} onChange={e => onRoutineChange(e.target.checked)} />
            自动回复普通消息与实习安排
          </label>}
          {!trial && strategy.auto_reply && <p className="text-sm text-ink-secondary">
            按会话上下文回复。问到岗时答预计一周内，实习周期按 HR 明确要求的月数回应；未给月数先询问。约面试交给你。
          </p>}
          {resume && (
            <label className="flex items-start gap-3 rounded-xl border border-line px-4 py-3">
              <input type="checkbox" aria-label="HR 索要时自动发送附件简历"
                className="mt-0.5 size-4 shrink-0 accent-[var(--accent)]"
                checked={strategy.auto_send_resume} disabled={pending || (!review.attachmentName && !strategy.auto_send_resume)}
                onChange={e => onResumeRequestChange(e.target.checked)} />
              <span className="min-w-0 space-y-1">
                <span className="block font-medium">HR 索要时自动发送附件简历</span>
                <span className="block text-[13px] leading-relaxed text-ink-secondary [overflow-wrap:anywhere]">
                  {review.attachmentName
                    ? <>仅今天（北京时间）有效，含本轮尚未处理的明确请求。只发 BOSS 内同名附件「{review.attachmentName}」，不重发。不含主动发送权限。</>
                    : '未核实简历原文件名，暂不能开启。'}
                </span>
              </span>
            </label>
          )}
          <PlanSummary strategy={strategy} resume={review.resume} attachmentName={review.attachmentName} trial={trial} />
          {!trial && (
            <div className="space-y-1 border-t border-line pt-3 text-[13px] leading-relaxed text-ink-secondary">
              <p>换微信、约面试交给你。全局设置和单条接管可进一步限制自动跟进。</p>
              <p>授权后会同步本轮会话。暂停新增或用完额度后仍按授权跟进；停止全部自动操作请在工作台撤销授权。</p>
            </div>
          )}
        </div>
        <div className="space-y-3 border-t border-line px-5 py-4">
          {!trial && (proactive || strategy.auto_send_resume) && !blocked && !error && (
            <p className="max-h-[12dvh] overflow-y-auto text-[13px] text-[var(--status-warn)] [overflow-wrap:anywhere]">
              请核对 BOSS 当前选中的同名附件内容：<strong>{review.attachmentName}</strong>
            </p>
          )}
          {(blocked || error) && <p role="alert" className="break-words text-[var(--status-err)]">{blocked || error}</p>}
          <div className="flex flex-wrap justify-end gap-2">
            <Button type="button" disabled={pending} onClick={onClose}>返回</Button>
            <Button type="button" variant="primary" loading={pending} disabled={!!blocked} onClick={onConfirm}>
              {trial ? '开始试跑（不外发）' : proactive ? '授权投递并尝试发附件' : resume ? '重新授权并恢复投递' : '授权并开始投递'}
            </Button>
          </div>
        </div>
      </div>
    </dialog>
  )
}
