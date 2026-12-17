import { Check, X } from 'lucide-react'
import { STAGE_META, STAGE_ORDER } from '@/lib/labels'
import { SubtleTag } from '@/components/ui/primitives'
import { cn } from '@/lib/utils'
import type { ApplicationStage, ProgressData, ProgressStep } from '@/types/api'

interface StandardPipelineProps {
  stageNormalized: ApplicationStage
  stageRawLabel?: string
  progressData?: ProgressData
}

function deriveSteps(stageNormalized: ApplicationStage, progressData?: ProgressData): ProgressStep[] {
  const explicit = progressData?.stages ?? progressData?.steps
  if (explicit && explicit.length > 0) return explicit

  const isRejected = stageNormalized === 'rejected'
  const currentIdx = isRejected ? 2 : STAGE_ORDER.indexOf(stageNormalized)

  return STAGE_ORDER.map((stageKey, idx) => {
    let status: ProgressStep['status'] = 'pending'
    if (isRejected) {
      if (idx < currentIdx) status = 'completed'
      else if (idx === currentIdx) status = 'rejected'
      else status = 'skipped'
    } else if (idx < currentIdx) {
      status = 'completed'
    } else if (idx === currentIdx) {
      status = stageKey === 'offer' ? 'completed' : 'current'
    }
    return {
      key: stageKey,
      label: STAGE_META[stageKey].label,
      status,
    }
  })
}

function StepNode({ status }: { status: ProgressStep['status'] }) {
  if (status === 'completed') {
    return (
      <span className="w-4 h-4 rounded-full bg-[var(--status-ok)] text-[#0A0B0E] flex items-center justify-center shrink-0">
        <Check className="w-2.5 h-2.5 stroke-[3]" />
      </span>
    )
  }
  if (status === 'current') {
    return (
      <span className="w-4 h-4 rounded-full bg-accent ring-4 ring-[var(--accent-soft)] flex items-center justify-center shrink-0">
        <span className="w-1.5 h-1.5 rounded-full bg-white" />
      </span>
    )
  }
  if (status === 'failed' || status === 'rejected') {
    return (
      <span className="w-4 h-4 rounded-full bg-[var(--status-err)] text-white flex items-center justify-center shrink-0">
        <X className="w-2.5 h-2.5 stroke-[3]" />
      </span>
    )
  }
  return (
    <span className="w-4 h-4 rounded-full bg-surface border border-line-strong flex items-center justify-center shrink-0">
      <span className="w-1 h-1 rounded-full bg-ink-muted" />
    </span>
  )
}

function LinearTrack({ steps }: { steps: ProgressStep[] }) {
  return (
    <div className="overflow-x-auto pb-1">
      <div className="flex items-start min-w-max pt-1">
        {steps.map((step, idx) => {
          const isLast = idx === steps.length - 1
          const lineDone = step.status === 'completed'
          const isErr = step.status === 'failed' || step.status === 'rejected'
          return (
            <div key={`${step.label}-${idx}`} className="flex items-start">
              <div className="flex flex-col items-center w-[84px] text-center">
                <StepNode status={step.status} />
                <span
                  className={cn(
                    'mt-1.5 text-xs leading-tight font-medium px-0.5',
                    step.status === 'current'
                      ? 'text-ink'
                      : step.status === 'completed'
                        ? 'text-ink-secondary'
                        : isErr
                          ? 'text-[var(--status-err)]'
                          : 'text-ink-muted'
                  )}
                >
                  {step.label}
                </span>
                {step.timestamp && (
                  <span className="text-xs font-mono text-ink-muted tabular-nums mt-0.5">
                    {step.timestamp}
                  </span>
                )}
              </div>
              {!isLast && (
                <div className="w-5 pt-[7px] flex items-center">
                  <div
                    className={cn(
                      'h-px w-full',
                      lineDone ? 'bg-[var(--status-ok)]/70' : 'bg-line-strong'
                    )}
                  />
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

export function StandardPipeline({
  stageNormalized,
  stageRawLabel,
  progressData,
}: StandardPipelineProps) {
  const hasMultiTracks = Boolean(progressData?.tracks && progressData.tracks.length > 0)
  const steps = deriveSteps(stageNormalized, progressData)

  return (
    <div className="space-y-3">
      {(progressData?.summary || stageRawLabel) && (
        <p className="text-xs text-ink-secondary">
          {progressData?.summary || stageRawLabel}
          {progressData?.next_action ? ` · 下一步：${progressData.next_action}` : ''}
        </p>
      )}

      {hasMultiTracks ? (
        <div className="space-y-2.5">
          {progressData!.tracks!.map((track, idx) => (
            <div
              key={`${track.title || track.name || idx}`}
              className="p-3 rounded-lg border border-line bg-muted space-y-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <p className="text-xs font-medium text-ink">
                    {track.title || track.name || `志愿 ${idx + 1}`}
                  </p>
                  {track.subtitle && (
                    <p className="text-xs text-ink-muted mt-0.5">{track.subtitle}</p>
                  )}
                </div>
                {(track.badge || track.status) && (
                  <SubtleTag
                    tone={
                      track.status === 'completed'
                        ? 'ok'
                        : track.status === 'rejected'
                          ? 'err'
                          : 'accent'
                    }
                  >
                    {track.badge || track.status}
                  </SubtleTag>
                )}
              </div>
              <LinearTrack steps={track.steps} />
            </div>
          ))}
        </div>
      ) : (
        <LinearTrack steps={steps} />
      )}
    </div>
  )
}
