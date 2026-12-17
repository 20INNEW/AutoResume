import React from 'react'
import { Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger'
  size?: 'xs' | 'sm' | 'md'
  loading?: boolean
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant = 'secondary', size = 'sm', loading, disabled, children, ...props }, ref) => {
    const variants: Record<NonNullable<ButtonProps['variant']>, string> = {
      primary:
        'bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] border border-transparent hover:bg-[var(--btn-primary-hover)]',
      secondary:
        'bg-transparent text-ink border border-line hover:bg-surface-hover hover:border-line-strong',
      ghost:
        'bg-transparent text-ink-secondary border border-transparent hover:bg-muted hover:text-ink',
      danger:
        'bg-transparent text-[var(--status-err)] border border-[var(--status-err)]/30 hover:bg-[var(--status-err)]/10',
    }

    const sizes: Record<NonNullable<ButtonProps['size']>, string> = {
      xs: 'h-7 px-2.5 text-xs gap-1.5 rounded-md',
      sm: 'h-8 px-3 text-[13px] gap-1.5 rounded-lg',
      md: 'h-9 px-4 text-[13px] gap-2 rounded-lg',
    }

    return (
      <button
        ref={ref}
        disabled={disabled || loading}
        className={cn(
          'inline-flex items-center justify-center font-medium transition-colors duration-150 whitespace-nowrap select-none disabled:opacity-40 disabled:pointer-events-none',
          variants[variant],
          sizes[size],
          className
        )}
        {...props}
      >
        {loading && <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" />}
        {children}
      </button>
    )
  }
)
Button.displayName = 'Button'

export type DotTone = 'neutral' | 'ok' | 'warn' | 'err' | 'accent'

export function StatusDot({
  tone = 'neutral',
  pulse = false,
  className,
}: {
  tone?: DotTone
  pulse?: boolean
  className?: string
}) {
  const colors: Record<DotTone, string> = {
    neutral: 'bg-ink-muted',
    ok: 'bg-[var(--status-ok)]',
    warn: 'bg-[var(--status-warn)]',
    err: 'bg-[var(--status-err)]',
    accent: 'bg-accent',
  }
  return (
    <span className={cn('relative inline-flex h-1.5 w-1.5 shrink-0', className)}>
      {pulse && (
        <span
          className={cn(
            'animate-ping absolute inline-flex h-full w-full rounded-full opacity-60',
            colors[tone]
          )}
        />
      )}
      <span className={cn('relative inline-flex rounded-full h-1.5 w-1.5', colors[tone])} />
    </span>
  )
}

export function SubtleTag({
  children,
  tone = 'neutral',
  className,
}: {
  children: React.ReactNode
  tone?: DotTone
  className?: string
}) {
  const toneClass: Record<DotTone, string> = {
    neutral: 'text-ink-secondary bg-muted border-line',
    ok: 'text-[var(--status-ok)] bg-[var(--status-ok)]/10 border-[var(--status-ok)]/20',
    warn: 'text-[var(--status-warn)] bg-[var(--status-warn)]/10 border-[var(--status-warn)]/20',
    err: 'text-[var(--status-err)] bg-[var(--status-err)]/10 border-[var(--status-err)]/20',
    accent: 'text-accent bg-accent-soft border-accent/25',
  }
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 px-2 py-0.5 text-xs font-medium rounded-md border leading-[1.4] max-w-full whitespace-normal break-words',
        toneClass[tone],
        className
      )}
    >
      {children}
    </span>
  )
}

export const Input = React.forwardRef<
  HTMLInputElement,
  React.InputHTMLAttributes<HTMLInputElement>
>(({ className, ...props }, ref) => (
  <input
    ref={ref}
    className={cn(
      'w-full h-8 px-2.5 text-[13px] bg-input-bg text-ink placeholder:text-ink-muted border border-line rounded-lg transition-colors focus:outline-none focus:border-line-strong disabled:opacity-50',
      className
    )}
    {...props}
  />
))
Input.displayName = 'Input'

export const Textarea = React.forwardRef<
  HTMLTextAreaElement,
  React.TextareaHTMLAttributes<HTMLTextAreaElement>
>(({ className, ...props }, ref) => (
  <textarea
    ref={ref}
    className={cn(
      'w-full px-3 py-2 text-[13px] leading-relaxed bg-input-bg text-ink placeholder:text-ink-muted border border-line rounded-lg transition-colors focus:outline-none focus:border-line-strong disabled:opacity-50',
      className
    )}
    {...props}
  />
))
Textarea.displayName = 'Textarea'

export function Select({
  className,
  children,
  ...props
}: React.SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select
      className={cn(
        'h-8 px-2.5 pr-7 text-[13px] bg-input-bg text-ink border border-line rounded-lg transition-colors focus:outline-none focus:border-line-strong',
        className
      )}
      {...props}
    >
      {children}
    </select>
  )
}

export function Switch({
  checked,
  onCheckedChange,
  disabled,
  id,
  ariaLabel,
}: {
  checked: boolean
  onCheckedChange: (checked: boolean) => void
  disabled?: boolean
  id?: string
  ariaLabel?: string
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        'relative inline-flex h-[18px] w-[32px] shrink-0 cursor-pointer items-center rounded-full border transition-colors duration-150 disabled:opacity-40',
        checked
          ? 'bg-accent border-accent'
          : 'bg-muted border-line-strong'
      )}
    >
      <span
        className={cn(
          'pointer-events-none block h-3 w-3 rounded-full bg-white transition-transform duration-150',
          checked ? 'translate-x-[15px]' : 'translate-x-[2px]'
        )}
      />
    </button>
  )
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn('animate-pulse rounded-lg bg-muted', className)} />
}
