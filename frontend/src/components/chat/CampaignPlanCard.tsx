import { ArrowRight } from 'lucide-react'
import { normalizeStrategy } from '@/api/client'
import { PlanSummary, planStatus } from '@/components/plan/PlanSummary'
import { Button } from '@/components/ui/primitives'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import type { ApplyCampaign } from '@/types/api'

interface CampaignPlanCardProps {
  payload: Record<string, unknown>
  activeCampaign: ApplyCampaign | null
}

export function CampaignPlanCard({ payload, activeCampaign }: CampaignPlanCardProps) {
  const setActiveTab = useWorkbenchStore((s) => s.setActiveTab)
  const current = activeCampaign?.id === String(payload.campaign_id) ? activeCampaign : null
  const strategy = current?.strategy ?? normalizeStrategy(payload.strategy)
  const monitoring = current && (current.authorized || current.status === 'running')

  return (
    <section className="mt-3 space-y-3 rounded-xl border border-line bg-surface p-4">
      <h3 className="text-sm font-semibold">
        {current ? planStatus(current) : '历史计划 · 仅供参考'}
      </h3>
      <PlanSummary strategy={strategy} trial={current?.dry_run && current.status === 'running'} />
      {current && !monitoring && current.missing_fields.length > 0 && (
        <p className="text-sm text-[var(--status-warn)]">
          待核对：{current.missing_fields.join('、')}
        </p>
      )}
      <Button
        type="button"
        className="w-full"
        onClick={() => setActiveTab(monitoring ? 'home' : 'boss_apply')}
      >
        {monitoring ? '查看任务进度' : current ? '去核对投递方案' : '查看当前方案'}
        <ArrowRight className="h-4 w-4" />
      </Button>
    </section>
  )
}
