import clsx from 'clsx'
import type { ChangeEvent } from 'react'

import type { ConnectorProfileFieldDescriptor } from './connectorProfileAuthoringContract'

function listText(value: unknown): string {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string').join('\n')
    : ''
}

function parseListText(value: string): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of value.split(/\r?\n|,/)) {
    const normalized = item.trim()
    if (!normalized || seen.has(normalized)) continue
    seen.add(normalized)
    result.push(normalized)
  }
  return result
}

function EmptyListWarning({ descriptor, value }: { descriptor: ConnectorProfileFieldDescriptor; value: unknown }) {
  // Only an authored empty list blocks; an unset value inherits the default.
  if (!descriptor.emptyListWarning || !Array.isArray(value) || value.length > 0) return null
  return (
    <div role="note" className="max-w-[320px] text-right text-[10px] text-[var(--status-warning-text)]">
      {descriptor.emptyListWarning}
    </div>
  )
}

export default function ConnectorProfileFieldControl({
  descriptor,
  value,
  disabled,
  onChange,
}: {
  descriptor: ConnectorProfileFieldDescriptor
  value: unknown
  disabled: boolean
  onChange: (value: unknown) => void
}) {
  if (descriptor.kind === 'boolean') {
    return (
      <label className={clsx('settings-toggle', disabled && 'opacity-50')}>
        <input
          type="checkbox"
          checked={Boolean(value)}
          disabled={disabled}
          aria-label={descriptor.label}
          onChange={(event: ChangeEvent<HTMLInputElement>) => onChange(event.target.checked)}
        />
        <span className="settings-toggle-knob" />
      </label>
    )
  }

  if (descriptor.kind === 'policy' || descriptor.kind === 'enum') {
    return (
      <select
        value={typeof value === 'string' ? value : String(descriptor.fallbackValue ?? '')}
        disabled={disabled}
        aria-label={descriptor.label}
        className="settings-select"
        onChange={(event: ChangeEvent<HTMLSelectElement>) => onChange(event.target.value)}
      >
        {(descriptor.options || []).map((option) => (
          <option key={option.value} value={option.value}>{option.label}</option>
        ))}
      </select>
    )
  }

  if (descriptor.kind === 'integer') {
    return (
      <input
        type="number"
        value={typeof value === 'number' ? value : value === null ? '' : Number(descriptor.fallbackValue ?? 0)}
        min={descriptor.min}
        max={descriptor.max}
        disabled={disabled}
        aria-label={descriptor.label}
        className="settings-input max-w-[180px] font-mono"
        placeholder={descriptor.nullable ? 'No connector cap' : undefined}
        onChange={(event: ChangeEvent<HTMLInputElement>) => {
          if (!event.target.value.trim() && descriptor.nullable) {
            onChange(null)
            return
          }
          const parsed = Number.parseInt(event.target.value, 10)
          if (!Number.isFinite(parsed)) return
          const bounded = Math.max(
            descriptor.min ?? Number.MIN_SAFE_INTEGER,
            Math.min(descriptor.max ?? Number.MAX_SAFE_INTEGER, parsed),
          )
          onChange(bounded)
        }}
      />
    )
  }

  if (descriptor.kind === 'stringList' && descriptor.options?.length) {
    const selected = new Set(Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [])
    const chips = (
      <div className="flex flex-wrap justify-end gap-1.5">
        {descriptor.options.map((option) => {
          const active = selected.has(option.value)
          return (
            <button
              key={option.value}
              type="button"
              disabled={disabled}
              aria-pressed={active}
              className={clsx(
                'rounded-lg border px-2 py-1 text-[10px] transition-colors disabled:opacity-50',
                active
                  ? 'border-ide-accent/60 bg-ide-accent/10 text-ide-accent'
                  : 'border-ide-border/60 text-ide-muted hover:text-ide-text',
              )}
              onClick={() => {
                const next = new Set(selected)
                if (active) next.delete(option.value)
                else next.add(option.value)
                onChange(descriptor.options?.map((item) => item.value).filter((item) => next.has(item)) || [])
              }}
            >
              {option.label}
            </button>
          )
        })}
      </div>
    )
    if (!descriptor.emptyListWarning) return chips
    return (
      <div className="flex flex-col items-end gap-1">
        {chips}
        <EmptyListWarning descriptor={descriptor} value={value} />
      </div>
    )
  }

  if (descriptor.kind === 'stringList') {
    const textarea = (
      <textarea
        value={listText(value)}
        disabled={disabled}
        aria-label={descriptor.label}
        className="settings-input min-h-[72px] w-full font-mono text-xs disabled:opacity-50"
        spellCheck={false}
        placeholder="One value per line"
        onChange={(event: ChangeEvent<HTMLTextAreaElement>) => onChange(parseListText(event.target.value))}
      />
    )
    if (!descriptor.emptyListWarning) return textarea
    return (
      <div className="flex w-full flex-col items-end gap-1">
        {textarea}
        <EmptyListWarning descriptor={descriptor} value={value} />
      </div>
    )
  }

  return (
    <input
      type="text"
      value={typeof value === 'string' ? value : String(descriptor.fallbackValue ?? '')}
      disabled={disabled}
      aria-label={descriptor.label}
      className="settings-input w-full max-w-[360px] font-mono text-xs disabled:opacity-50"
      spellCheck={false}
      onChange={(event: ChangeEvent<HTMLInputElement>) => onChange(event.target.value)}
    />
  )
}
