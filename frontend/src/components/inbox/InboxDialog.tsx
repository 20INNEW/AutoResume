import { useEffect, useId, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

interface InboxDialogProps {
  title: string
  busy: boolean
  onDismiss: () => void
  children: ReactNode
}

export function InboxDialog({ title, busy, onDismiss, children }: InboxDialogProps) {
  const titleId = useId()
  const root = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = root.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])

  return (
    <dialog
      ref={root}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) onDismiss()
      }}
      className="m-auto w-[min(460px,calc(100%-2rem))] max-h-[90dvh] overflow-y-auto rounded-2xl border border-line bg-surface text-ink text-sm p-5 shadow-xl backdrop:bg-black/35"
    >
      <div className="mb-4 flex items-center justify-between gap-3">
        <h2 id={titleId} className="text-base font-semibold">{title}</h2>
        <button type="button" aria-label="关闭" disabled={busy} onClick={onDismiss}
          className="rounded-lg p-1.5 text-ink-secondary hover:bg-muted">
          <X className="size-4" />
        </button>
      </div>
      {children}
    </dialog>
  )
}
