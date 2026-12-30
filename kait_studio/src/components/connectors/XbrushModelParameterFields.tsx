import type { ChangeEvent } from 'react'

type XbrushParameterType = 'string' | 'number' | 'boolean' | 'string[]'

export interface XbrushParameterDefinition {
  name: string
  type: XbrushParameterType
  required: boolean
  default?: unknown
  enum?: Array<string | number | boolean>
  min?: number
  max?: number
  maxItems?: number
  format?: string
}

interface XbrushModelParameterFieldsProps {
  operation: string
  modelId: string
  metadata?: Record<string, unknown>
  values: Record<string, unknown>
  onChange: (name: string, value: unknown | undefined) => void
}

const PARAMETER_TYPES = new Set<XbrushParameterType>(['string', 'number', 'boolean', 'string[]'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function nonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized || null
}

function finiteNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

export function normalizeXbrushParameterDefinitions(metadata: unknown): XbrushParameterDefinition[] {
  if (!isRecord(metadata) || !Array.isArray(metadata.params)) return []
  const definitions: XbrushParameterDefinition[] = []
  const names = new Set<string>()
  metadata.params.forEach((raw) => {
    if (!isRecord(raw)) return
    const name = nonEmptyString(raw.name)
    const type = nonEmptyString(raw.type) as XbrushParameterType | null
    if (!name || !type || !PARAMETER_TYPES.has(type) || names.has(name)) return
    const definition: XbrushParameterDefinition = {
      name,
      type,
      required: raw.required === true,
    }
    if ('default' in raw) definition.default = raw.default
    if (Array.isArray(raw.enum)) {
      const values = raw.enum.filter(
        (value): value is string | number | boolean => ['string', 'number', 'boolean'].includes(typeof value),
      )
      if (values.length > 0) definition.enum = values
    }
    const min = finiteNumber(raw.min)
    const max = finiteNumber(raw.max)
    const maxItems = finiteNumber(raw.maxItems)
    if (min !== undefined) definition.min = min
    if (max !== undefined) definition.max = max
    if (maxItems !== undefined && Number.isInteger(maxItems) && maxItems >= 0) definition.maxItems = maxItems
    const format = nonEmptyString(raw.format)
    if (format) definition.format = format
    names.add(name)
    definitions.push(definition)
  })
  return definitions
}

export function formatXbrushParameterName(name: string): string {
  return name
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ')
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((part) => {
      const normalized = part.toLowerCase()
      if (normalized === 'id') return 'ID'
      if (normalized === 'url') return 'URL'
      if (normalized === 'urls') return 'URLs'
      return `${part.charAt(0).toUpperCase()}${part.slice(1).toLowerCase()}`
    })
    .join(' ')
}

function enumToken(value: string | number | boolean): string {
  return JSON.stringify(value)
}

function parseStringArray(value: string): string[] | undefined {
  const items = value
    .split(/[\n,]/)
    .map((item) => item.trim())
    .filter(Boolean)
  return items.length > 0 ? items : undefined
}

function parameterHint(definition: XbrushParameterDefinition): string | null {
  const parts: string[] = []
  if ('default' in definition) parts.push(`default=${JSON.stringify(definition.default)}`)
  if (definition.min !== undefined) parts.push(`min=${definition.min}`)
  if (definition.max !== undefined) parts.push(`max=${definition.max}`)
  if (definition.maxItems !== undefined) parts.push(`maxItems=${definition.maxItems}`)
  if (definition.format) parts.push(`format=${definition.format}`)
  return parts.length > 0 ? parts.join(' · ') : null
}

export default function XbrushModelParameterFields({
  operation,
  modelId,
  metadata,
  values,
  onChange,
}: XbrushModelParameterFieldsProps) {
  const definitions = normalizeXbrushParameterDefinitions(metadata)
  if (!modelId || definitions.length === 0) return null

  return (
    <div
      className="generate-ops-option-fields generate-ops-xbrush-params"
      data-testid={`generate-xbrush-params-${operation}`}
    >
      {definitions.map((definition) => {
        const fieldId = `generate-xbrush-${operation}-${modelId}-${definition.name}`
        const label = formatXbrushParameterName(definition.name)
        const hint = parameterHint(definition)
        const current = values[definition.name]

        return (
          <div
            className="generate-ops-option-field"
            key={`${operation}-${modelId}-${definition.name}`}
            data-testid={`generate-xbrush-param-${operation}-${definition.name}`}
          >
            <label htmlFor={fieldId}>
              {label}{definition.required ? ' *' : ''}
            </label>

            {definition.enum ? (
              <select
                id={fieldId}
                className="settings-input w-full"
                value={current === undefined ? '' : enumToken(current as string | number | boolean)}
                onChange={(event: ChangeEvent<HTMLSelectElement>) => {
                  onChange(definition.name, event.target.value ? JSON.parse(event.target.value) : undefined)
                }}
              >
                <option value="">—</option>
                {definition.enum.map((value) => (
                  <option key={enumToken(value)} value={enumToken(value)}>{String(value)}</option>
                ))}
              </select>
            ) : definition.type === 'number' ? (
              <input
                id={fieldId}
                className="settings-input w-full"
                type="number"
                value={typeof current === 'number' ? current : ''}
                min={definition.min}
                max={definition.max}
                onChange={(event: ChangeEvent<HTMLInputElement>) => {
                  const next = event.target.value === '' ? undefined : Number(event.target.value)
                  onChange(definition.name, typeof next === 'number' && Number.isFinite(next) ? next : undefined)
                }}
              />
            ) : definition.type === 'boolean' ? (
              <select
                id={fieldId}
                className="settings-input w-full"
                value={typeof current === 'boolean' ? String(current) : ''}
                onChange={(event: ChangeEvent<HTMLSelectElement>) => {
                  onChange(definition.name, event.target.value === '' ? undefined : event.target.value === 'true')
                }}
              >
                <option value="">—</option>
                <option value="true">true</option>
                <option value="false">false</option>
              </select>
            ) : definition.type === 'string[]' ? (
              <textarea
                id={fieldId}
                className="settings-input w-full font-mono"
                rows={3}
                value={Array.isArray(current) ? current.filter((item): item is string => typeof item === 'string').join('\n') : ''}
                onChange={(event: ChangeEvent<HTMLTextAreaElement>) => {
                  onChange(definition.name, parseStringArray(event.target.value))
                }}
              />
            ) : (
              <input
                id={fieldId}
                className="settings-input w-full"
                type={definition.format === 'url' ? 'url' : 'text'}
                value={typeof current === 'string' ? current : ''}
                onChange={(event: ChangeEvent<HTMLInputElement>) => {
                  onChange(definition.name, event.target.value || undefined)
                }}
              />
            )}

            {hint && <p className="generate-ops-option-hint">{hint}</p>}
          </div>
        )
      })}
    </div>
  )
}
