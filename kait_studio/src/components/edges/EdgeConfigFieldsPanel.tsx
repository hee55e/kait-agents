import { useEffect, useMemo, useState } from 'react'
import type { EdgeFieldSchema, EdgeTypeInfo } from '../../api/client'
import { PropertySection, PropertyField } from './common'
import ExpandedEditorModal, { ExpandEditorButton } from '../common/ExpandedEditorModal'

type EdgeData = Record<string, unknown>

interface EdgeConfigFieldsPanelProps {
  edgeType: EdgeTypeInfo
  edgeData: EdgeData
  onChange: (updates: Partial<EdgeData>) => void
}

const isJsonType = (fieldType: string) => fieldType === 'array' || fieldType === 'object'

const getDefaultValue = (field: EdgeFieldSchema) => {
  if (field.default !== undefined) return field.default
  if (field.type === 'array') return []
  if (field.type === 'object') return {}
  if (field.type === 'boolean') return false
  if (field.type === 'integer' || field.type === 'number') return 0
  return ''
}

function EdgeConfigFieldsPanel({ edgeType, edgeData, onChange }: EdgeConfigFieldsPanelProps) {
  const [expanded, setExpanded] = useState(true)
  const fields = edgeType.config_fields || []

  const initialDrafts = useMemo(() => {
    const drafts: Record<string, string> = {}
    fields.forEach((field) => {
      if (!isJsonType(field.type)) return
      const value = edgeData[field.name] ?? getDefaultValue(field)
      try {
        drafts[field.name] = JSON.stringify(value, null, 2)
      } catch {
        drafts[field.name] = ''
      }
    })
    return drafts
  }, [fields, edgeData])

  const [jsonDrafts, setJsonDrafts] = useState<Record<string, string>>(initialDrafts)
  const [jsonErrors, setJsonErrors] = useState<Record<string, string | null>>({})
  const [expandedJsonField, setExpandedJsonField] = useState<string | null>(null)

  useEffect(() => {
    setJsonDrafts(initialDrafts)
    setJsonErrors({})
  }, [initialDrafts])

  if (fields.length === 0) return null

  const handleJsonChange = (field: EdgeFieldSchema, rawValue: string) => {
    setJsonDrafts((prev) => ({ ...prev, [field.name]: rawValue }))
    try {
      const parsed = JSON.parse(rawValue)
      setJsonErrors((prev) => ({ ...prev, [field.name]: null }))
      onChange({ [field.name]: parsed } as Partial<EdgeData>)
    } catch {
      setJsonErrors((prev) => ({ ...prev, [field.name]: 'Invalid JSON format' }))
    }
  }

  return (
    <PropertySection title="Config" expanded={expanded} onToggle={() => setExpanded(!expanded)}>
      <div className="space-y-3">
        {fields.map((field) => {
          const value = edgeData[field.name] ?? getDefaultValue(field)
          const helper = field.description

          if (field.enum && field.enum.length > 0) {
            return (
              <PropertyField key={field.name} label={field.name} helper={helper}>
                <select
                  aria-label={field.name}
                  className="input-sm"
                  value={typeof value === 'string' ? value : ''}
                  onChange={(e) => onChange({ [field.name]: e.target.value } as Partial<EdgeData>)}
                >
                  {field.enum.map((option) => (
                    <option key={option} value={option}>{option}</option>
                  ))}
                </select>
              </PropertyField>
            )
          }

          if (field.type === 'boolean') {
            const checked = value === true
            return (
              <PropertyField key={field.name} label={field.name} helper={helper}>
                <label className="flex items-center gap-2 text-xs text-ide-muted">
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(e) => onChange({ [field.name]: e.target.checked } as Partial<EdgeData>)}
                  />
                  <span>{checked ? 'Enabled' : 'Disabled'}</span>
                </label>
              </PropertyField>
            )
          }

          if (field.type === 'integer' || field.type === 'number') {
            return (
              <PropertyField key={field.name} label={field.name} helper={helper}>
                <input
                  type="number"
                  className="input-sm"
                  value={typeof value === 'number' ? value : ''}
                  onChange={(e) => {
                    const nextValue = e.target.value === '' ? undefined : Number(e.target.value)
                    onChange({ [field.name]: nextValue } as Partial<EdgeData>)
                  }}
                />
              </PropertyField>
            )
          }

          if (isJsonType(field.type)) {
            const draftValue = jsonDrafts[field.name] ?? ''
            const isExpanded = expandedJsonField === field.name
            return (
              <PropertyField key={field.name} label={field.name} helper={helper}>
                <div className="mb-1 flex justify-end">
                  <ExpandEditorButton
                    onClick={() => setExpandedJsonField(field.name)}
                    title="Expand editor"
                  />
                </div>
                <textarea
                  className="input-sm font-mono text-xs min-h-[120px]"
                  value={draftValue}
                  onChange={(e) => handleJsonChange(field, e.target.value)}
                />
                {jsonErrors[field.name] && (
                  <div className="text-3xs text-ide-error mt-1">{jsonErrors[field.name]}</div>
                )}
                <ExpandedEditorModal
                  open={isExpanded}
                  onClose={() => setExpandedJsonField(null)}
                  title={`${field.name} (JSON)`}
                  subtitle={helper}
                  closeLabel="Close"
                >
                  <textarea
                    value={draftValue}
                    onChange={(e) => handleJsonChange(field, e.target.value)}
                    rows={20}
                    className="input h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
                  />
                </ExpandedEditorModal>
              </PropertyField>
            )
          }

          return (
            <PropertyField key={field.name} label={field.name} helper={helper}>
              <input
                type="text"
                className="input-sm"
                value={typeof value === 'string' ? value : ''}
                onChange={(e) => onChange({ [field.name]: e.target.value } as Partial<EdgeData>)}
              />
            </PropertyField>
          )
        })}
      </div>
    </PropertySection>
  )
}

export default EdgeConfigFieldsPanel
