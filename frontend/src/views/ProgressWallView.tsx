import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ExternalLink } from 'lucide-react'
import { api } from '@/api/client'
import { Button, Input, Select, Skeleton, StatusDot, SubtleTag } from '@/components/ui/primitives'
import { DeliveryQueue } from '@/components/progress/DeliveryQueue'
import { StandardPipeline } from '@/components/progress/StandardPipeline'
import { SandboxedWidgetFrame } from '@/components/progress/SandboxedWidgetFrame'
import { CHANNEL_LABEL, formatCompanySize, STAGE_META } from '@/lib/labels'
import { cn, formatTime } from '@/lib/utils'
import type { ApplicationItem, ApplicationStage } from '@/types/api'

export function ProgressWallView() {
  const [view, setView] = useState<'queue' | 'wall'>('queue')
  return (
    <div className="max-w-6xl mx-auto px-4 sm:px-7 py-6 space-y-5">
      <div className="flex flex-wrap gap-4 justify-between items-center">
        <h1 className="text-[22px] font-semibold">岗位进度</h1>
        <div className="flex gap-1 p-1 bg-muted rounded-lg">
          {(['queue', 'wall'] as const).map(v => (
            <button key={v} aria-pressed={view === v} onClick={() => setView(v)}
              className={cn('text-[13px] py-1.5 px-3 rounded-md', view === v ? 'bg-surface shadow-sm text-accent font-semibold' : 'text-ink-secondary')}>
              {v === 'queue' ? '本轮岗位' : '企业进度墙'}
            </button>
          ))}
        </div>
      </div>
      {view === 'queue' ? <DeliveryQueue/> : <ApplicationWall/>}
    </div>
  )
}

function ApplicationWall() {
  const [query, setQuery] = useState('')
  const [channelFilter, setChannelFilter] = useState('all')
  const [stageFilter, setStageFilter] = useState('all')
  const [forceStandardMap, setForceStandardMap] = useState<Record<string, boolean>>({})

  const { data: applications = [], isLoading: appsLoading, error } = useQuery({
    queryKey: ['applications'], queryFn: api.listApplications, refetchInterval: 25_000,
  })

  const filteredApps = useMemo(() => {
    return applications.filter((a) => {
      if (channelFilter !== 'all' && a.channel !== channelFilter) return false
      if (stageFilter !== 'all' && a.stage_normalized !== stageFilter) return false
      if (query.trim()) {
        const q = query.trim().toLowerCase()
        const hay = `${a.company_name} ${a.job_title} ${a.industry} ${a.stage_raw_label}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [applications, channelFilter, stageFilter, query])


  if (error) return <p role="alert">无法加载历史记录：{error.message}</p>
  return (
    <div className="space-y-4">
      {!appsLoading && applications.length === 0 ? (
        <div className="py-20 text-center max-w-sm mx-auto space-y-1.5">
          <p className="text-sm font-medium text-ink">暂无已投递企业记录</p>
          <p className="text-xs text-ink-secondary leading-relaxed">
            已有申请的后续进展会显示在这里。
          </p>
        </div>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              className="w-52"
              placeholder="搜索企业或岗位..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <Select value={channelFilter} onChange={(e) => setChannelFilter(e.target.value)}>
              <option value="all">全部渠道</option>
              <option value="portal">企业官网</option>
              <option value="boss">Boss直聘</option>
            </Select>
            <Select value={stageFilter} onChange={(e) => setStageFilter(e.target.value)}>
              <option value="all">全部阶段</option>
              {(Object.keys(STAGE_META) as ApplicationStage[]).map((k) => (
                <option key={k} value={k}>
                  {STAGE_META[k].label}
                </option>
              ))}
            </Select>
            <span className="ml-auto font-mono text-xs text-ink-muted tabular-nums">
              {filteredApps.length} 条
            </span>
          </div>

          {appsLoading ? (
            <div className="space-y-3">
              <Skeleton className="h-44 w-full" />
              <Skeleton className="h-44 w-full" />
            </div>
          ) : (
            <div className="space-y-4">
              {filteredApps.map((app: ApplicationItem) => {
                const idKey = String(app.id)
                const stageMeta = STAGE_META[app.stage_normalized] ?? STAGE_META.applied
                const hasSandbox = Boolean(app.render_mode === 'sandbox_html' && app.widget_html)
                const useSandbox = hasSandbox && !forceStandardMap[idKey]
                const sizeText = formatCompanySize(app.company_size)

                return (
                  <article
                    key={app.id}
                    className="rounded-xl border border-line bg-surface overflow-hidden"
                  >
                    <div className="px-4 py-3 border-b border-line flex flex-wrap items-center justify-between gap-3">
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="text-[13.5px] font-medium text-ink">
                            {app.company_name}
                          </h3>
                          {sizeText && <SubtleTag>{sizeText}</SubtleTag>}
                          <span className="text-xs text-ink-secondary truncate">
                            {app.job_title}
                          </span>
                          <span className="inline-flex items-center gap-1.5 text-xs text-ink-secondary">
                            <StatusDot tone={stageMeta.tone} />
                            <span>{stageMeta.label}</span>
                          </span>
                        </div>

                        <div className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
                          <span>{CHANNEL_LABEL[app.channel] || app.channel}</span>
                          <span>·</span>
                          <span>{app.industry}</span>
                          {app.city && (
                            <>
                              <span>·</span>
                              <span>{app.city}</span>
                            </>
                          )}
                          {app.salary_range && (
                            <>
                              <span>·</span>
                              <span className="text-ink-secondary tabular-nums">
                                {app.salary_range}
                              </span>
                            </>
                          )}
                          {app.match_score != null && app.match_score > 0 && (
                            <>
                              <span>·</span>
                              <span className="font-mono text-ink-secondary tabular-nums">
                                匹配 {Math.round(app.match_score)}%
                              </span>
                            </>
                          )}
                          <span>·</span>
                          <span className="font-mono tabular-nums">
                            {formatTime(app.updated_at)}
                          </span>
                          {(app.progress_url || app.portal_url) && (
                            <>
                              <span>·</span>
                              <a
                                href={app.progress_url || app.portal_url}
                                target="_blank"
                                rel="noreferrer"
                                className="inline-flex items-center gap-0.5 text-ink-secondary hover:text-ink"
                              >
                                进度页 <ExternalLink className="w-3 h-3" />
                              </a>
                            </>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-1.5 shrink-0">
                        {hasSandbox && (
                          <Button
                            variant="ghost"
                            size="xs"
                            onClick={() =>
                              setForceStandardMap((prev) => ({
                                ...prev,
                                [idKey]: !prev[idKey],
                              }))
                            }
                          >
                            {useSandbox ? '通用视图' : '专属视图'}
                          </Button>
                        )}
                      </div>
                    </div>

                    <div className="p-4">
                      {useSandbox && app.widget_html ? (
                        <SandboxedWidgetFrame
                          widgetHtml={app.widget_html}
                          companyName={app.company_name}
                          companyDomain={app.company_domain}
                          jobTitle={app.job_title}
                          stageNormalized={app.stage_normalized}
                          stageRawLabel={app.stage_raw_label}
                          progressData={app.progress_data}
                          templateVersion={app.template_version}
                        />
                      ) : (
                        <StandardPipeline
                          stageNormalized={app.stage_normalized}
                          stageRawLabel={app.stage_raw_label}
                          progressData={app.progress_data}
                        />
                      )}
                    </div>
                  </article>
                )
              })}
            </div>
          )}
        </>
      )}
    </div>
  )
}
