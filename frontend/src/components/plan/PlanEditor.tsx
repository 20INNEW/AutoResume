import { Check, Plus, X } from 'lucide-react'
import { Button, Input, Select, Switch } from '@/components/ui/primitives'
import { formatCompanySize, formatRecruitmentType, HR_ACTIVE_FILTER_LABEL } from '@/lib/labels'
import { cn } from '@/lib/utils'
import type { CampaignStrategy, HrActiveFilter, MatchedRole } from '@/types/api'

export interface PlanForm {
  strategy: CampaignStrategy
  city: string
  role: string
  daily: string
  monthly: string
  limit: string
}

export function editPlan(strategy: CampaignStrategy, attachmentOptIn = false): PlanForm {
  return {
    // A historical plan or assistant edit is not consent to send an attachment.
    strategy: { ...strategy, send_resume_on_match: attachmentOptIn && strategy.send_resume_on_match },
    city: '',
    role: '',
    daily: String(strategy.salary_min_daily ?? ''),
    monthly: String(strategy.salary_min_k ?? ''),
    limit: String(strategy.daily_limit),
  }
}

function withInput(values: string[], input: string) {
  return [...new Set([...values, ...input.split(/[,，、\n]/).map(v => v.trim()).filter(Boolean)])]
}

export function buildStrategy(form: PlanForm, reviewed: boolean): CampaignStrategy {
  const s = form.strategy
  // Include text that is still focused; no blur-time writes or pending PATCHes.
  const roles = withInput(s.target_roles, form.role)
  const cities = withInput(s.target_cities, form.city)
  return {
    ...s,
    target_roles: roles,
    target_cities: cities,
    salary_min_daily: form.daily.trim() ? Number(form.daily) : null,
    salary_min_k: form.monthly.trim() ? Number(form.monthly) : null,
    daily_limit: s.fill_quota ? 150 : Number(form.limit),
    preferences_reviewed: reviewed,
    channels: ['boss'],
    auto_submit_portal: false,
    boss_greeting_mode: 'custom_only',
  }
}

export function validationError(s: CampaignStrategy) {
  const conflict = s.target_cities.filter(c => s.excluded_cities.includes(c))
  if (conflict.length) return '意向城市与排除城市重复：' + conflict.join('、') + '。请保留其中一项。'
  if (s.salary_min_daily !== null && (!Number.isSafeInteger(s.salary_min_daily) || s.salary_min_daily <= 0))
    return '日薪请填正整数，或留空表示不限。'
  if (s.salary_min_k !== null && (!Number.isSafeInteger(s.salary_min_k) || s.salary_min_k <= 0))
    return '月薪请填整数（千元），或留空表示不限。'
  if (!Number.isInteger(s.daily_limit) || s.daily_limit < 1 || s.daily_limit > 150)
    return '每日投递目标请填 1 到 150 之间的整数。'
  return ''
}

function Choices({
  label, values, options, onChange, format = v => v, hints,
}: {
  label: string
  values: string[]
  options: string[]
  onChange: (values: string[]) => void
  format?: (v: string) => string
  hints?: Record<string, string>
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-2">
      {[...new Set([...options, ...values])].map(v => {
        const selected = values.includes(v)
        return (
          <button
            key={v}
            type="button"
            title={hints?.[v]}
            aria-pressed={selected}
            onClick={() => onChange(selected ? values.filter(other => other !== v) : [...values, v])}
            className={cn(
              'inline-flex min-h-8 max-w-full items-center gap-1 rounded-lg border px-3 py-1 transition-colors [overflow-wrap:anywhere]',
              selected ? 'border-accent bg-accent-soft font-medium text-accent' :
                'border-line text-ink-secondary hover:border-line-strong hover:bg-muted'
            )}
          >
            {selected && <Check className="h-3.5 w-3.5 shrink-0" />}
            {format(v)}
          </button>
        )
      })}
    </div>
  )
}

function AddChoice({ label, input, onInput, onAdd }: {
  label: string
  input: string
  onInput: (v: string) => void
  onAdd: () => void
}) {
  return (
    <div className="flex gap-2">
      <Input
        aria-label={label}
        value={input}
        className="h-9 min-w-0 text-sm"
        placeholder={label + '，多个用逗号分开'}
        onChange={e => onInput(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
            e.preventDefault()
            onAdd()
          }
        }}
      />
      <Button type="button" className="h-9" disabled={!input.trim()} onClick={onAdd} aria-label={'添加' + label}>
        <Plus className="h-4 w-4" />添加
      </Button>
    </div>
  )
}

const extraFields = {
  excluded_cities: '排除城市',
  excluded_keywords: '排除词',
  target_industries: '行业',
  experience_levels: '经验',
  degree_requirements: '学历',
  company_sizes: '公司规模',
  priority_companies: '优先企业',
} as const

function ExtraPreferences({ value, change }: {
  value: CampaignStrategy
  change: (v: Partial<CampaignStrategy>) => void
}) {
  const keys = (Object.keys(extraFields) as (keyof typeof extraFields)[]).filter(k =>
    value[k].length && !(k === 'company_sizes' && value[k].length === 4))
  if (!keys.length && !value.prefer_small_mid_first) return null
  return (
    <div className="space-y-2 border-t border-line pt-4">
      <p className="font-medium">其他偏好</p>
      <div className="flex flex-wrap gap-2">
        {keys.map(k => value[k].map(v => (
          <Button
            key={k + v} type="button" size="xs"
            onClick={() => change({ [k]: k === 'company_sizes' && value[k].length === 1
              ? ['big', 'mid', 'small', 'startup'] : value[k].filter(item => item !== v) })}
            aria-label={'移除' + extraFields[k] + ' ' + v}
            className="max-w-full text-[13px]"
          >
            <span className="truncate">{extraFields[k]}：{k === 'company_sizes' ? formatCompanySize(v) : v}</span>
            <X className="h-3.5 w-3.5 shrink-0" />
          </Button>
        )))}
        {value.prefer_small_mid_first && (
          <Button type="button" size="xs" onClick={() => change({ prefer_small_mid_first: false })}>
            中小企业优先 <X className="h-3.5 w-3.5" />
          </Button>
        )}
      </div>
    </div>
  )
}

function Option({ label, hint, checked, onChange }: {
  label: string
  hint?: string
  checked: boolean
  onChange: (v: boolean) => void
}) {
  return (
    <div className="flex items-center justify-between gap-3">
      <div>
        <p>{label}</p>
        {hint && <p className="mt-0.5 text-[13px] text-ink-secondary">{hint}</p>}
      </div>
      <Switch ariaLabel={label} checked={checked} onCheckedChange={onChange} />
    </div>
  )
}

export function PlanEditor({ form, roles, onChange }: {
  form: PlanForm
  roles: MatchedRole[]
  onChange: (form: PlanForm) => void
}) {
  const s = form.strategy
  const edit = (patch: Partial<PlanForm>) => onChange({ ...form, ...patch })
  const change = (patch: Partial<CampaignStrategy>) => edit({ strategy: { ...s, ...patch } })
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-[1.15fr_1fr]">
      <section className="min-w-0 space-y-4 rounded-2xl border border-line bg-surface p-4 sm:p-5">
        <div className="space-y-2.5">
          <h2 className="font-semibold">想找什么岗位？</h2>
          {roles.length > 0 && <p className="text-[13px] text-ink-secondary">按这份简历推荐，可多选或自行添加。</p>}
          {(roles.length > 0 || s.target_roles.length > 0) && (
            <Choices label="岗位方向" values={s.target_roles} options={roles.map(r => r.role)}
              hints={Object.fromEntries(roles.map(r => [r.role, r.why_match]))}
              onChange={target_roles => change({ target_roles })} />
          )}
          <AddChoice label="其他岗位" input={form.role} onInput={role => edit({ role })}
            onAdd={() => edit({ role: '', strategy: { ...s, target_roles: withInput(s.target_roles, form.role) } })} />
        </div>
        <div className="space-y-2.5">
          <h2 className="font-semibold">愿意在哪些城市工作？</h2>
          <Choices label="意向城市" values={s.target_cities} options={['北京', '上海', '广州', '深圳', '杭州', '成都']}
            onChange={target_cities => change({ target_cities })} />
          <AddChoice label="其他城市" input={form.city} onInput={city => edit({ city })}
            onAdd={() => edit({ city: '', strategy: { ...s, target_cities: withInput(s.target_cities, form.city) } })} />
        </div>
        <div className="space-y-2.5">
          <h2 className="font-semibold">想找实习，还是正式工作？</h2>
          <Choices label="招聘类型" values={s.recruitment_types} options={['intern', 'campus', 'social', 'autumn', 'spring']}
            format={formatRecruitmentType} onChange={recruitment_types => change({ recruitment_types })} />
        </div>
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <label className="space-y-1.5">
              <span className="font-medium">实习日薪下限（元）</span>
              <Input className="h-9 text-sm" inputMode="numeric" placeholder="不限" value={form.daily}
                onChange={e => edit({ daily: e.target.value })} />
            </label>
            <label className="space-y-1.5">
              <span className="font-medium">全职月薪下限（K）</span>
              <Input className="h-9 text-sm" inputMode="decimal" placeholder="不限" value={form.monthly}
                onChange={e => edit({ monthly: e.target.value })} />
            </label>
          </div>
          <div className="grid items-center gap-3 sm:grid-cols-2">
            <Option label="接受薪资面议" checked={s.allow_negotiable_salary}
              onChange={allow_negotiable_salary => change({ allow_negotiable_salary })} />
            <label className="flex flex-wrap items-center justify-between gap-x-1 gap-y-2">
              <span className="font-medium">HR 活跃度</span>
              <Select className="h-9 text-sm" value={s.hr_active_filter}
                onChange={e => change({ hr_active_filter: e.target.value as HrActiveFilter })}>
                {Object.entries(HR_ACTIVE_FILTER_LABEL).map(([v, text]) => <option key={v} value={v}>{text}</option>)}
              </Select>
            </label>
          </div>
        </div>
        <ExtraPreferences value={s} change={change} />
      </section>
      <section className="min-w-0 space-y-5 rounded-2xl border border-line bg-surface p-4 sm:p-5">
        <div className="space-y-3.5">
          <h2 className="font-semibold">每天最多联系多少个岗位？</h2>
          <Option label="尽量用满当日额度" hint="以 BOSS 剩余额度为准，合适的岗位不够就停。"
            checked={s.fill_quota} onChange={fill_quota => change({ fill_quota })} />
          {!s.fill_quota && (
            <label className="flex items-center justify-between gap-2">
              每日目标（1–150）
              <Input className="h-9 w-24 text-center text-sm tabular-nums" inputMode="numeric" value={form.limit}
                onChange={e => edit({ limit: e.target.value })} />
            </label>
          )}
          <Option label="每天重复投递" hint="关闭时仅运行本轮。开启后持续到暂停或撤销。"
            checked={s.repeat_daily} onChange={repeat_daily => change({ repeat_daily })} />
        </div>
        <div className="space-y-4 border-t border-line pt-5">
          <h2 className="font-semibold">打招呼后，哪些事交给 AI？</h2>
          <Option label="匹配后主动发送附件简历" hint="每轮需单独开启。招呼已确认、平台允许且无新消息才尝试；收件人或附件不明则不发。"
            checked={s.send_resume_on_match} onChange={send_resume_on_match => change({ send_resume_on_match })} />
          <Option label="边投边聊，自动回复普通问题" hint="开启后，即使用完新增额度，仍会跟进已授权会话。"
            checked={s.auto_reply} onChange={auto_reply => change({ auto_reply })} />
          <Option label="HR 索要时自动发送附件简历" hint="仅在 HR 明确索要时发送，已发过的不重发。可独立开启，无需授权普通回复。"
            checked={s.auto_send_resume} onChange={auto_send_resume => change({ auto_send_resume })} />
          {(s.send_resume_on_match || s.auto_send_resume) &&
            <p className="text-[13px] leading-relaxed text-[var(--status-warn)]">
              只发 BOSS 账号内已选的同名附件，不从本地上传。请先核对文件内容。
            </p>}
          <p className="rounded-xl bg-accent-soft px-3.5 py-3 text-[13px] leading-relaxed text-ink-secondary">
            换微信或约面试时，AI 会暂停这条会话并提醒你接手，不影响其他会话。
          </p>
        </div>
      </section>
    </div>
  )
}
