import { type ClassValue, clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function formatRmb(value?: number | null, digits = 4): string {
  const n = typeof value === 'number' && Number.isFinite(value) ? value : 0
  if (n === 0) return '¥0.00'
  if (n >= 1) return `¥${n.toFixed(2)}`
  if (n >= 0.01) return `¥${n.toFixed(3)}`
  return `¥${n.toFixed(digits)}`
}

export function formatPercent(value?: number | null): string {
  const n = typeof value === 'number' && Number.isFinite(value) ? value : 0
  const pct = n <= 1 && n >= 0 ? n * 100 : n
  return `${pct.toFixed(1)}%`
}

const NAIVE_ISO_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?$/

export function parseIsoDate(iso?: string | null): Date | null {
  if (!iso) return null
  const trimmed = iso.trim()
  if (!trimmed) return null
  // SQLite strips timezone offsets from UTC datetimes; normalize naive ISO strings as UTC
  const normalized = NAIVE_ISO_RE.test(trimmed) ? `${trimmed.replace(' ', 'T')}Z` : trimmed
  const d = new Date(normalized)
  return Number.isNaN(d.getTime()) ? null : d
}

export function formatTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = parseIsoDate(iso)
  if (!d) return iso
  const now = new Date()
  const diffSec = Math.floor((now.getTime() - d.getTime()) / 1000)
  if (diffSec < 60 && diffSec >= -30) return '刚刚'
  if (diffSec < 3600 && diffSec >= 0) return `${Math.floor(diffSec / 60)} 分钟前`
  if (diffSec < 86400 && diffSec >= 0) return `${Math.floor(diffSec / 3600)} 小时前`
  const pad = (x: number) => String(x).padStart(2, '0')
  const sameYear = d.getFullYear() === now.getFullYear()
  return sameYear
    ? `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
    : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

export function formatTokens(n?: number | null): string {
  const v = typeof n === 'number' && Number.isFinite(n) ? n : 0
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`
  return String(v)
}

export function safeJsonParse<T>(raw: unknown, fallback: T): T {
  if (raw == null) return fallback
  if (typeof raw === 'object') return raw as T
  if (typeof raw === 'string') {
    try {
      return JSON.parse(raw) as T
    } catch {
      return fallback
    }
  }
  return fallback
}
