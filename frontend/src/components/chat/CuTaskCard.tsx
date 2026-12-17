import { normalizeCuTaskPayload } from '@/api/client'
import { formatRmb } from '@/lib/utils'
import type { CuTaskStatus } from '@/types/api'

const RECORDED_STATE: Record<CuTaskStatus, string> = {
  running: '当时执行中',
  handed_off: '已转人工',
  completed: '已完成',
  stopped: '已停止',
  failed: '失败',
}

// Historical browser requests are read-only. Do not load old pages, screenshots or task controls.
export function CuTaskCard({ payload }: { payload: Record<string, unknown> }) {
  const task = normalizeCuTaskPayload(payload)
  return (
    <details className="mt-3 space-y-2 rounded-xl border border-line bg-muted p-3.5 text-[13px] leading-6 text-ink-secondary">
      <summary className="cursor-pointer font-medium text-ink">
        浏览器操作记录 · {RECORDED_STATE[task.status]}
        {task.cost_rmb != null && task.cost_rmb > 0 && ' · ' + formatRmb(task.cost_rmb)}
      </summary>
      {task.goal && <p>{task.goal}</p>}
      {task.steps.length > 0 && (
        <ol className="list-decimal space-y-1 pl-5 marker:font-mono">
          {task.steps.map((step, i) => (
            <li key={i}>
              <p>{step.label}</p>
              {step.detail && step.detail !== step.label && <p className="text-ink-muted">{step.detail}</p>}
            </li>
          ))}
        </ol>
      )}
      {task.hitl_reason && <p>{task.hitl_reason}</p>}
      {task.summary && <p>{task.summary}</p>}
      {task.error && <p className="text-[var(--status-err)]">{task.error}</p>}
    </details>
  )
}
