import { formatCompanySize, formatHrActiveFilter, formatRecruitmentType } from '@/lib/labels'
import type { ApplyCampaign, CampaignStrategy } from '@/types/api'

export function planStatus(plan: ApplyCampaign) {
  if (plan.dry_run && plan.status === 'running') return '只读试跑中'
  if (plan.authorization_status === 'stopped') return '授权已撤销'
  if (plan.authorized) {
    if (plan.authorization_status === 'paused') return '已暂停新增 · 跟进按授权执行'
    if (plan.status === 'running') return '正在投递'
    return '本轮已结束 · 授权仍有效'
  }
  if (plan.dry_run) return '试跑已结束 · 未授权外发'
  return '待确认的草稿'
}

export function missingPreferences(strategy: CampaignStrategy) {
  const missing: string[] = []
  if (!strategy.target_roles.length) missing.push('岗位方向')
  if (!strategy.target_cities.length) missing.push('城市')
  if (!strategy.recruitment_types.length) missing.push('招聘类型')
  return missing
}

export function PlanSummary({
  strategy: s,
  resume,
  attachmentName,
  trial = false,
}: {
  strategy: CampaignStrategy
  resume?: string
  attachmentName?: string
  trial?: boolean
}) {
  const pay = [
    s.salary_min_daily != null ? '日薪 ≥ ' + s.salary_min_daily + ' 元' : '',
    s.salary_min_k != null ? '月薪 ≥ ' + s.salary_min_k + 'K' : '',
  ].filter(Boolean).join('、') || '不限'
  const rows = [
    ['分析简历', resume],
    ['历史渠道', s.channels.includes('portal') ? '包含官网（已停用）' : ''],
    ['岗位', s.target_roles.join('、') || '待选择'],
    ['城市', s.target_cities.join('、') || '待选择'],
    ['排除城市', s.excluded_cities.join('、')],
    ['招聘类型', s.recruitment_types.map(formatRecruitmentType).join('、') || '待选择'],
    ['薪资', pay + (s.allow_negotiable_salary ? ' · 接受面议' : ' · 不接受面议')],
    ['HR 活跃度', formatHrActiveFilter(s.hr_active_filter)],
    ['行业', s.target_industries.join('、')],
    ['工作经验', s.experience_levels.join('、')],
    ['学历', s.degree_requirements.join('、')],
    ['公司规模', s.company_sizes.length === 4 ? '不限' : s.company_sizes.map(formatCompanySize).join('、')],
    ['优先考虑', [s.prefer_small_mid_first ? '中小企业' : '', ...s.priority_companies].filter(Boolean).join('、')],
    ['排除词', s.excluded_keywords.join('、')],
    ['投递目标', trial ? '仅评估，不发送' : [
      s.fill_quota ? '用满当日剩余额度（最多 150 个）' : '每日最多 ' + s.daily_limit + ' 个',
      s.repeat_daily ? '每日重复' : '仅本轮',
    ].join(' · ')],
    ['普通问答', !trial && s.auto_reply ? '允许 AI 自动回复' : '不自动回复'],
    ['主动发简历', !trial && s.send_resume_on_match ? '允许 · 招呼已确认、平台允许且无新消息时尝试' : '不主动发送'],
    ['HR 索要时', !trial && s.auto_send_resume
      ? (s.auto_reply ? '允许自动发送，已发过不重发' : '仅授权当日（北京时间）自动发送，含本轮待处理的明确请求。已发过不重发。')
      : '由我处理'],
    ['核对文件名', !trial && (s.send_resume_on_match || s.auto_send_resume)
      ? attachmentName || '请在投递方案中核对原文件名' : ''],
    ['附件来源', !trial && (s.send_resume_on_match || s.auto_send_resume)
      ? '仅使用 BOSS 账号当前选中的同名附件，不从本地上传。收件人或附件无法核验时不发。' : ''],
  ]
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 text-sm leading-relaxed">
      {rows.map(([key, value]) => value && (
        <div key={key} className="contents">
          <dt className="text-ink-secondary">{key}</dt>
          <dd className="text-ink [overflow-wrap:anywhere]">{value}</dd>
        </div>
      ))}
    </dl>
  )
}
