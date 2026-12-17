import { useCallback, useEffect, useRef, useState } from 'react'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { StandardPipeline } from '@/components/progress/StandardPipeline'
import type { ApplicationStage, ProgressData } from '@/types/api'

interface SandboxedWidgetFrameProps {
  widgetHtml: string
  companyName: string
  companyDomain: string
  jobTitle?: string
  stageNormalized: ApplicationStage
  stageRawLabel?: string
  progressData: ProgressData
  templateVersion?: number
}

export function SandboxedWidgetFrame({
  widgetHtml,
  companyName,
  companyDomain,
  jobTitle,
  stageNormalized,
  stageRawLabel,
  progressData,
}: SandboxedWidgetFrameProps) {
  const theme = useWorkbenchStore((s) => s.theme)
  const iframeRef = useRef<HTMLIFrameElement | null>(null)
  const [frameHeight, setFrameHeight] = useState<number>(176)
  const [loaded, setLoaded] = useState<boolean>(false)
  const [fallbackReason, setFallbackReason] = useState<string | null>(null)

  const postPayload = useCallback(() => {
    const win = iframeRef.current?.contentWindow
    if (!win) return
    try {
      win.postMessage(
        {
          type: 'RENDER_PROGRESS',
          payload: {
            theme,
            company_name: companyName,
            company_domain: companyDomain,
            job_title: jobTitle,
            stage_normalized: stageNormalized,
            stage_raw_label: stageRawLabel,
            ...progressData,
          },
        },
        '*'
      )
    } catch {
      setFallbackReason('专属视图渲染异常，已切换通用视图')
    }
  }, [theme, companyName, companyDomain, jobTitle, stageNormalized, stageRawLabel, progressData])

  useEffect(() => {
    setFallbackReason(null)
    setLoaded(false)
    setFrameHeight(176)
  }, [widgetHtml])

  useEffect(() => {
    if (!widgetHtml.trim()) {
      setFallbackReason('企业模板为空')
      return
    }
    if (loaded || fallbackReason) return
    const timer = setTimeout(() => {
      setFallbackReason('专属视图加载超时，已切换通用视图')
    }, 4500)
    return () => clearTimeout(timer)
  }, [widgetHtml, loaded, fallbackReason])

  // Re-inject payload on theme switch or data change
  useEffect(() => {
    if (loaded && !fallbackReason) {
      postPayload()
    }
  }, [loaded, fallbackReason, postPayload])

  useEffect(() => {
    const handleMessage = (event: MessageEvent) => {
      if (!iframeRef.current || event.source !== iframeRef.current.contentWindow) {
        return
      }
      const data = event.data
      if (!data || typeof data !== 'object') return

      const msgType = String((data as Record<string, unknown>).type ?? '').toUpperCase()

      if (msgType === 'WIDGET_READY' || msgType === 'READY') {
        setLoaded(true)
        postPayload()
        return
      }

      if (msgType === 'WIDGET_ERROR' || msgType === 'ERROR') {
        const msg = String((data as Record<string, unknown>).message ?? '沙箱渲染异常')
        setFallbackReason(msg)
        return
      }

      if (
        msgType === 'RESIZE' ||
        msgType === 'WIDGET_HEIGHT' ||
        msgType === 'PROGRESS_WIDGET_HEIGHT' ||
        msgType === 'SET_HEIGHT' ||
        typeof (data as Record<string, unknown>).height === 'number'
      ) {
        const rawHeight = Number((data as Record<string, unknown>).height)
        if (Number.isFinite(rawHeight) && rawHeight > 40) {
          const next = Math.min(Math.max(Math.ceil(rawHeight), 96), 560)
          setFrameHeight((prev) => (Math.abs(next - prev) <= 1 ? prev : next))
        }
      }
    }

    window.addEventListener('message', handleMessage)
    return () => window.removeEventListener('message', handleMessage)
  }, [postPayload])

  if (fallbackReason || !widgetHtml.trim()) {
    return (
      <div className="space-y-2">
        <p className="text-xs text-[var(--status-warn)]">{fallbackReason}</p>
        <StandardPipeline
          stageNormalized={stageNormalized}
          stageRawLabel={stageRawLabel}
          progressData={progressData}
        />
      </div>
    )
  }

  return (
    <div className="rounded-lg border border-line bg-canvas overflow-hidden">
      <iframe
        ref={iframeRef}
        title={`${companyName} 专属进度视图`}
        sandbox="allow-scripts"
        srcDoc={widgetHtml}
        style={{ height: `${frameHeight}px` }}
        className="w-full block border-0 bg-transparent transition-[height] duration-150"
        onLoad={() => {
          setLoaded(true)
          postPayload()
        }}
        onError={() => {
          setFallbackReason('专属视图加载失败，已切换通用视图')
        }}
      />
    </div>
  )
}
