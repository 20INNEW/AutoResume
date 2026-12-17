export function HitlRequestCard({ payload }: { payload: Record<string, unknown> }) {
  const fields = Array.isArray(payload.missing_fields) ? payload.missing_fields : []
  const labels = fields.map((field) => {
    if (typeof field === 'string') return field
    return String(field?.label ?? field?.key ?? field?.field_key ?? '')
  }).filter(Boolean)

  return (
    <div className="mt-3 space-y-1 rounded-xl border border-line bg-muted p-3.5 text-[13px] leading-6 text-ink-secondary">
      <p className="font-medium text-ink">
        人工协助记录{payload.company_name ? ' · ' + String(payload.company_name) : ''}
      </p>
      {payload.reason != null && <p>{String(payload.reason)}</p>}
      {labels.length > 0 && <p>当时待补充：{labels.join('、')}</p>}
    </div>
  )
}
