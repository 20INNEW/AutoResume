import { useEffect } from 'react'
import { X } from 'lucide-react'
import { useWorkbenchStore } from '@/stores/useWorkbenchStore'
import { StatusDot } from '@/components/ui/primitives'

export function ToastViewport() {
  const toasts = useWorkbenchStore((s) => s.toasts)
  const dismissToast = useWorkbenchStore((s) => s.dismissToast)

  useEffect(() => {
    if (toasts.length === 0) return
    const timer = setInterval(() => {
      const now = Date.now()
      for (const t of toasts) {
        if (now - t.createdAt > 5000) dismissToast(t.id)
      }
    }, 1000)
    return () => clearInterval(timer)
  }, [toasts, dismissToast])

  if (toasts.length === 0) return null

  return (
    <div
      aria-live="polite"
      className="fixed top-3 left-1/2 -translate-x-1/2 z-50 flex flex-col gap-2 w-96 max-w-[calc(100vw-2rem)] pointer-events-none"
    >
      {toasts.map((t) => {
        const tone =
          t.level === 'success'
            ? 'ok'
            : t.level === 'warning'
              ? 'warn'
              : t.level === 'error'
                ? 'err'
                : 'accent'
        return (
          <div
            key={t.id}
            style={{ boxShadow: 'var(--shadow-float)' }}
            className="flex items-start gap-2.5 px-3.5 py-2.5 bg-surface border border-line rounded-xl text-[13px]"
          >
            <StatusDot tone={tone} className="mt-1.5" />
            <div className="min-w-0 flex-1">
              <p className="font-medium text-ink leading-snug">{t.title}</p>
              {t.message && (
                <p className="text-ink-secondary mt-0.5 leading-snug break-words">{t.message}</p>
              )}
            </div>
            <button
              type="button"
              onClick={() => dismissToast(t.id)}
              className="pointer-events-auto p-0.5 text-ink-muted hover:text-ink rounded"
              aria-label="关闭通知"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )
      })}
    </div>
  )
}
