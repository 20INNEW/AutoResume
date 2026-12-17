import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'
import type { EChartsOption } from 'echarts'
import { cn } from '@/lib/utils'

interface EChartBoxProps {
  option: EChartsOption
  className?: string
  height?: number
}

export function EChartBox({ option, className, height = 270 }: EChartBoxProps) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)

  useEffect(() => {
    const el = containerRef.current
    if (!el) return

    const instance = echarts.init(el, undefined, { renderer: 'canvas' })
    chartRef.current = instance

    const ro = new ResizeObserver(() => {
      instance.resize()
    })
    ro.observe(el)

    return () => {
      ro.disconnect()
      instance.dispose()
      chartRef.current = null
    }
  }, [])

  useEffect(() => {
    if (chartRef.current) {
      chartRef.current.setOption(option, { notMerge: true })
    }
  }, [option])

  return (
    <div
      ref={containerRef}
      style={{ height: `${height}px` }}
      className={cn('w-full', className)}
    />
  )
}
