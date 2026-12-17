import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { EChartsOption } from 'echarts'
import { api } from '@/api/client'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { EChartBox } from '@/components/charts/EChartBox'
import { Skeleton, StatusDot } from '@/components/ui/primitives'
import { CHANNEL_LABEL, formatLlmPurpose, formatModelWithEffort } from '@/lib/labels'
import { formatPercent, formatRmb, formatTime, formatTokens } from '@/lib/utils'
import type { JobChannel } from '@/types/api'

export function AnalyticsView() {
  const theme = useWorkbenchStore((s) => s.theme)
  const isDark = theme === 'dark'

  const { data: overview, isLoading, error: overviewError } = useQuery({
    queryKey: ['analytics'],
    queryFn: api.getAnalyticsOverview,
  })
  const { data: llmUsage = [], error: usageError, isLoading: loadingUsage } = useQuery({
    queryKey: ['llm-usage'],
    queryFn: () => api.listLlmUsage(40),
  })

  // Refined muted theme-aware chart tokens
  const chartColors = useMemo(
    () =>
      isDark
        ? {
            text: '#8B929E',
            ink: '#F3F4F6',
            gridLine: 'rgba(255,255,255,0.06)',
            axisLine: 'rgba(255,255,255,0.10)',
            tooltipBg: '#161922',
            tooltipBorder: 'rgba(255,255,255,0.12)',
            series: ['#818CF8', '#34D399', '#94A3B8', '#60A5FA', '#FBBF24', '#A78BFA'],
            barPrimary: '#818CF8',
            barSecondary: '#34D399',
            lineCache: '#34D399',
          }
        : {
            text: '#63636B',
            ink: '#18181B',
            gridLine: '#F0EFEF',
            axisLine: '#E7E5E4',
            tooltipBg: '#FFFFFF',
            tooltipBorder: '#E7E5E4',
            series: ['#4F46E5', '#047857', '#52525B', '#2563EB', '#B45309', '#7C3AED'],
            barPrimary: '#18181B',
            barSecondary: '#047857',
            lineCache: '#047857',
          },
    [isDark]
  )

  const tooltipBase = useMemo(
    () => ({
      backgroundColor: chartColors.tooltipBg,
      borderColor: chartColors.tooltipBorder,
      borderWidth: 1,
      textStyle: { color: chartColors.ink, fontSize: 12 },
    }),
    [chartColors]
  )

  const industryOption: EChartsOption = useMemo(() => {
    const items = overview?.by_industry ?? []
    return {
      color: chartColors.series,
      tooltip: { ...tooltipBase, trigger: 'item', formatter: '{b}: {c} ({d}%)' },
      legend: {
        orient: 'vertical',
        right: 4,
        top: 'middle',
        itemWidth: 8,
        itemHeight: 8,
        textStyle: { fontSize: 12, color: chartColors.text },
      },
      series: [
        {
          type: 'pie',
          radius: ['52%', '74%'],
          center: ['36%', '50%'],
          label: { show: false },
          itemStyle: {
            borderRadius: 4,
            borderColor: isDark ? '#111318' : '#FFFFFF',
            borderWidth: 2,
          },
          data: items.map((i) => ({ name: i.name, value: i.count })),
        },
      ],
    }
  }, [overview, chartColors, tooltipBase, isDark])

  const companyOption: EChartsOption = useMemo(() => {
    const items = [...(overview?.by_company ?? [])].slice(0, 7).reverse()
    return {
      tooltip: { ...tooltipBase, trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 8, right: 20, top: 8, bottom: 8, containLabel: true },
      xAxis: {
        type: 'value',
        minInterval: 1,
        axisLabel: { color: chartColors.text, fontSize: 12 },
        splitLine: { lineStyle: { color: chartColors.gridLine } },
      },
      yAxis: {
        type: 'category',
        data: items.map((c) => c.name),
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: chartColors.ink, fontSize: 12 },
      },
      series: [
        {
          name: '投递',
          type: 'bar',
          barMaxWidth: 14,
          itemStyle: { color: chartColors.barPrimary, borderRadius: [0, 4, 4, 0] },
          data: items.map((c) => c.count),
        },
        ...(items.some((c) => (c.interviews ?? 0) > 0)
          ? [
              {
                name: '面试',
                type: 'bar' as const,
                barMaxWidth: 14,
                itemStyle: { color: chartColors.barSecondary, borderRadius: [0, 4, 4, 0] },
                data: items.map((c) => c.interviews ?? 0),
              },
            ]
          : []),
      ],
    }
  }, [overview, chartColors, tooltipBase])

  const channelOption: EChartsOption = useMemo(() => {
    const raw = overview?.by_channel ?? []
    const ordered = raw.filter(c => c.channel === 'boss' || c.count > 0).map(c => ({
      ...c,
      label: CHANNEL_LABEL[c.channel as JobChannel] || c.label,
    }))
    return {
      tooltip: { ...tooltipBase, trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: {
        top: 0,
        left: 'center',
        itemWidth: 8,
        itemHeight: 8,
        textStyle: { fontSize: 12, color: chartColors.text },
      },
      grid: { left: 8, right: 12, top: 34, bottom: 12, containLabel: true },
      xAxis: {
        type: 'category',
        data: ordered.map((c) => c.label),
        axisLine: { lineStyle: { color: chartColors.axisLine } },
        axisLabel: { color: chartColors.text, fontSize: 12, interval: 0 },
      },
      yAxis: {
        type: 'value',
        minInterval: 1,
        axisLabel: { color: chartColors.text, fontSize: 12 },
        splitLine: { lineStyle: { color: chartColors.gridLine } },
      },
      series: [
        {
          name: '投递',
          type: 'bar',
          barMaxWidth: 22,
          itemStyle: { color: chartColors.barPrimary, borderRadius: [4, 4, 0, 0] },
          data: ordered.map((c) => c.count),
        },
        {
          name: '面试',
          type: 'bar',
          barMaxWidth: 22,
          itemStyle: { color: chartColors.barSecondary, borderRadius: [4, 4, 0, 0] },
          data: ordered.map((c) => c.interviews ?? 0),
        },
      ],
    }
  }, [overview, chartColors, tooltipBase])

  const funnelOption: EChartsOption = useMemo(() => {
    const items = overview?.funnel ?? []
    return {
      color: chartColors.series,
      tooltip: { ...tooltipBase, trigger: 'item', formatter: '{b}: {c}' },
      series: [
        {
          type: 'funnel',
          left: '6%',
          right: '38%',
          top: 10,
          bottom: 10,
          minSize: '26%',
          sort: 'none',
          gap: 3,
          label: {
            show: true,
            position: 'right',
            formatter: '{b}  {c}',
            color: chartColors.ink,
            fontSize: 12,
          },
          labelLine: {
            length: 12,
            lineStyle: { color: chartColors.axisLine },
          },
          itemStyle: { borderWidth: 0 },
          data: items.map((f) => ({ name: f.label, value: f.count })),
        },
      ],
    }
  }, [overview, chartColors, tooltipBase])

  const costOption: EChartsOption = useMemo(() => {
    const rows = overview?.daily_cost ?? []
    return {
      tooltip: { ...tooltipBase, trigger: 'axis' },
      legend: {
        top: 0,
        left: 'center',
        itemWidth: 8,
        itemHeight: 8,
        textStyle: { fontSize: 12, color: chartColors.text },
      },
      grid: { left: 10, right: 16, top: 48, bottom: 12, containLabel: true },
      xAxis: {
        type: 'category',
        data: rows.map((r) => r.date),
        axisLine: { lineStyle: { color: chartColors.axisLine } },
        axisLabel: { color: chartColors.text, fontSize: 12 },
      },
      yAxis: [
        {
          type: 'value',
          name: '费用 (¥)',
          nameGap: 12,
          nameTextStyle: { color: chartColors.text, fontSize: 12 },
          axisLabel: { color: chartColors.text, fontSize: 12, formatter: '¥{value}' },
          splitLine: { lineStyle: { color: chartColors.gridLine } },
        },
        {
          type: 'value',
          name: '缓存命中 (%)',
          nameGap: 12,
          min: 0,
          max: 100,
          nameTextStyle: { color: chartColors.lineCache, fontSize: 12 },
          axisLabel: { color: chartColors.lineCache, fontSize: 12, formatter: '{value}%' },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: 'AI 费用',
          type: 'bar',
          barMaxWidth: 20,
          itemStyle: { color: chartColors.barPrimary, borderRadius: [4, 4, 0, 0] },
          data: rows.map((r) => Number(r.cost_rmb.toFixed(4))),
        },
        {
          name: '缓存命中率',
          type: 'line',
          yAxisIndex: 1,
          smooth: true,
          symbol: 'circle',
          symbolSize: 5,
          lineStyle: { width: 2, color: chartColors.lineCache },
          itemStyle: { color: chartColors.lineCache },
          data: rows.map((r) => {
            const pct = r.cache_hit_rate <= 1 ? r.cache_hit_rate * 100 : r.cache_hit_rate
            return Number(pct.toFixed(1))
          }),
        },
      ],
    }
  }, [overview, chartColors, tooltipBase])

  const hasAnyApps = (overview?.summary.total_applications ?? 0) > 0
  const hasAnyCost = llmUsage.length > 0 || !!overview?.summary.total_cost_rmb || !!overview?.summary.today_cost_rmb

  if (overviewError || usageError) return <p role="alert" className="p-6 text-sm">统计读取失败：{(overviewError || usageError)?.message}</p>
  if (isLoading || loadingUsage) {
    return (
      <div className="max-w-4xl mx-auto px-7 py-6 space-y-4">
        <Skeleton className="h-20 w-full" />
        <div className="grid grid-cols-2 gap-4">
          <Skeleton className="h-64 w-full" />
          <Skeleton className="h-64 w-full" />
        </div>
      </div>
    )
  }

  if (!hasAnyApps && !hasAnyCost) {
    return (
      <div className="py-28 text-center">
        <p className="text-sm text-ink-secondary">暂无统计数据</p>
      </div>
    )
  }

  return (
    <div className="max-w-4xl mx-auto px-7 py-6 space-y-6">
      {/* Compact hairline stat strip (hide empty 0-count application cards when no apps exist yet) */}
      {hasAnyApps ? (
        <div className="grid grid-cols-2 sm:grid-cols-4 border border-line rounded-xl divide-y sm:divide-y-0 sm:divide-x divide-line bg-surface">
          <div className="px-4 py-3">
            <p className="text-xs text-ink-muted">累计投递</p>
            <p className="font-mono text-xl font-semibold text-ink tabular-nums mt-0.5">
              {overview?.summary.total_applications ?? 0}
            </p>
          </div>
          <div className="px-4 py-3">
            <p className="text-xs text-ink-muted">进入面试</p>
            <p className="font-mono text-xl font-semibold text-ink tabular-nums mt-0.5">
              {overview?.summary.active_interviews ?? 0}
            </p>
          </div>
          <div className="px-4 py-3">
            <p className="text-xs text-ink-muted">Offer / OC</p>
            <p className="font-mono text-xl font-semibold text-[var(--status-ok)] tabular-nums mt-0.5">
              {overview?.summary.offers ?? 0}
            </p>
          </div>
          <div className="px-4 py-3">
            <p className="text-xs text-ink-muted">今日费用 · 缓存命中</p>
            <div className="flex items-baseline gap-2 mt-0.5">
              <span className="font-mono text-xl font-semibold text-ink tabular-nums">
                {formatRmb(overview?.summary.today_cost_rmb, 3)}
              </span>
              <span className="font-mono text-xs text-[var(--status-ok)] tabular-nums">
                {formatPercent(overview?.summary.cache_hit_rate)}
              </span>
            </div>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-3 border border-line rounded-xl divide-y sm:divide-y-0 sm:divide-x divide-line bg-surface">
          <div className="px-4 py-3">
            <p className="text-xs text-ink-muted">今日 AI 费用</p>
            <p className="font-mono text-xl font-semibold text-ink tabular-nums mt-0.5">
              {formatRmb(overview?.summary.today_cost_rmb, 4)}
            </p>
          </div>
          <div className="px-4 py-3">
            <p className="text-xs text-ink-muted">累计 AI 费用</p>
            <p className="font-mono text-xl font-semibold text-ink tabular-nums mt-0.5">
              {formatRmb(overview?.summary.total_cost_rmb, 4)}
            </p>
          </div>
          <div className="px-4 py-3">
            <p className="text-xs text-ink-muted">上下文缓存命中率</p>
            <p className="font-mono text-xl font-semibold text-[var(--status-ok)] tabular-nums mt-0.5">
              {formatPercent(overview?.summary.cache_hit_rate)}
            </p>
          </div>
        </div>
      )}

      {/* 4 Recruitment Charts (when applications exist) */}
      {hasAnyApps && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="rounded-xl border border-line bg-surface p-4 space-y-2">
            <p className="text-xs font-medium text-ink">行业分布</p>
            <EChartBox option={industryOption} height={220} />
          </div>

          <div className="rounded-xl border border-line bg-surface p-4 space-y-2">
            <p className="text-xs font-medium text-ink">重点企业排行</p>
            <EChartBox option={companyOption} height={220} />
          </div>

          <div className="rounded-xl border border-line bg-surface p-4 space-y-2">
            <p className="text-xs font-medium text-ink">渠道转化</p>
            <EChartBox option={channelOption} height={220} />
          </div>

          <div className="rounded-xl border border-line bg-surface p-4 space-y-2">
            <p className="text-xs font-medium text-ink">转化漏斗</p>
            <EChartBox option={funnelOption} height={220} />
          </div>
        </div>
      )}

      {/* 5th Dimension: Daily AI Cost & Cache Hit Rate */}
      {hasAnyCost && (
        <div className="rounded-xl border border-line bg-surface p-4 space-y-2">
          <div className="flex items-center justify-between">
            <p className="text-xs font-medium text-ink">AI 费用与缓存命中</p>
            <span className="inline-flex items-center gap-1.5 text-xs text-ink-muted">
              <StatusDot tone={overview?.summary.is_off_peak ? 'ok' : 'warn'} />
              {overview?.summary.is_off_peak ? '低峰时段' : '标准时段'}
            </span>
          </div>
          <EChartBox option={costOption} height={240} />
        </div>
      )}

      {/* Compact LLM Usage Ledger */}
      {hasAnyCost && (
        <div className="rounded-xl border border-line bg-surface overflow-hidden">
          <div className="px-4 py-2.5 border-b border-line flex items-center justify-between">
            <span className="text-xs font-medium text-ink">DeepSeek 调用账本</span>
            <span className="font-mono text-xs text-ink-muted tabular-nums">
              {llmUsage.length} 条记录
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="border-b border-line text-ink-muted">
                <tr>
                  <th className="text-left font-normal px-4 py-2">时间</th>
                  <th className="text-left font-normal px-3 py-2">用途</th>
                  <th className="text-left font-normal px-3 py-2">模型</th>
                  <th className="text-right font-normal px-3 py-2">缓存命中 / 未命中</th>
                  <th className="text-right font-normal px-3 py-2">输出</th>
                  <th className="text-right font-normal px-4 py-2">费用</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line font-mono text-xs">
                {llmUsage.map((row) => (
                  <tr key={row.id} className="hover:bg-muted">
                    <td className="px-4 py-2 text-ink-muted tabular-nums whitespace-nowrap">
                      {formatTime(row.created_at)}
                    </td>
                    <td className="px-3 py-2 font-sans text-ink">{formatLlmPurpose(row.purpose)}</td>
                    <td className="px-3 py-2 text-ink-secondary whitespace-nowrap">
                      {formatModelWithEffort(row.model, row.reasoning_effort)}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">
                      <span className="text-[var(--status-ok)]">
                        {formatTokens(row.input_cache_hit)}
                      </span>
                      <span className="text-ink-muted"> / {formatTokens(row.input_cache_miss)}</span>
                    </td>
                    <td className="px-3 py-2 text-right text-ink-secondary tabular-nums">
                      {formatTokens(row.output_tokens)}
                    </td>
                    <td className="px-4 py-2 text-right text-ink tabular-nums whitespace-nowrap">
                      {formatRmb(row.cost_rmb, 5)}
                      {row.is_off_peak && (
                        <span className="ml-1 text-xs text-[var(--status-ok)]">低峰</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}
