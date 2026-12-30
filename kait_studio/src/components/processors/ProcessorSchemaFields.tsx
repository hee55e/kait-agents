import { useCallback, useEffect, useState, type ChangeEvent } from 'react'
import ExpandedEditorModal, { ExpandEditorButton } from '../common/ExpandedEditorModal'
import { useTranslation } from '../../locales'
import type { JsonSchemaType, ProcessorConfigSchema } from './processorEditorConfig'
import { Field, toReadableLabel, CALM_CONTROL_FIELD_CLASSNAME, CALM_CONTROL_SELECT_CLASSNAME, CALM_CONTROL_CODE_TEXTAREA_CLASSNAME } from './ProcessorEditorField'

interface SchemaConfigFieldProps {
  fieldKey: string
  schema: ProcessorConfigSchema
  value: unknown
  required?: boolean
  onChange: (value: unknown) => void
}

interface JsonConfigEditorProps {
  label: string
  helper?: string
  value: unknown
  strictJson?: boolean
  rows?: number
  onChange: (value: unknown) => void
}

interface RawConfigEditorProps {
  value: Record<string, unknown>
  onChange: (value: Record<string, unknown>) => void
}

function getSchemaTypes(type: ProcessorConfigSchema['type']): JsonSchemaType[] {
  if (!type) return []
  return Array.isArray(type) ? type : [type]
}

function JsonConfigEditor({ label, helper, value, strictJson = true, rows = 6, onChange }: JsonConfigEditorProps) {
  const { t } = useTranslation()
  const serializeValue = useCallback((currentValue: unknown) => {
    if (currentValue === undefined || currentValue === null) return ''
    if (!strictJson && typeof currentValue === 'string') return currentValue
    try {
      return JSON.stringify(currentValue, null, 2)
    } catch {
      return String(currentValue)
    }
  }, [strictJson])

  const [draft, setDraft] = useState<string>(() => serializeValue(value))
  const [parseError, setParseError] = useState<string | null>(null)
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    setDraft(serializeValue(value))
  }, [value, serializeValue])

  const commitDraft = () => {
    const trimmed = draft.trim()
    if (!trimmed) {
      onChange(undefined)
      setParseError(null)
      return
    }

    try {
      const parsed = JSON.parse(draft)
      onChange(parsed)
      setParseError(null)
    } catch {
      if (strictJson) {
        setParseError(t('processorEditor.schema.invalidJson'))
      } else {
        onChange(draft)
        setParseError(null)
      }
    }
  }

  const closeExpanded = () => {
    commitDraft()
    setExpanded(false)
  }

  return (
    <Field
      label={label}
      helper={helper}
      action={(
        <ExpandEditorButton
          onClick={() => setExpanded(true)}
          title={t('common.expandEditor')}
        />
      )}
    >
      <textarea
        value={draft}
        rows={rows}
        onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setDraft(e.target.value)}
        onBlur={commitDraft}
        className={CALM_CONTROL_CODE_TEXTAREA_CLASSNAME}
      />
      {parseError && (
        <p className="text-xs text-[var(--status-danger-text)] mt-2">{parseError}</p>
      )}

      <ExpandedEditorModal
        open={expanded}
        onClose={closeExpanded}
        title={label}
        subtitle={helper}
        closeLabel={t('common.close')}
      >
        <textarea
          value={draft}
          rows={20}
          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setDraft(e.target.value)}
          className="input h-full min-h-[460px] resize-none font-mono text-sm leading-relaxed"
        />
      </ExpandedEditorModal>
    </Field>
  )
}

export function RawConfigEditor({ value, onChange }: RawConfigEditorProps) {
  const { t } = useTranslation()
  return (
    <JsonConfigEditor
      label={t('processorEditor.schema.rawConfig')}
      helper={t('processorEditor.schema.rawConfigHint')}
      value={value}
      strictJson
      rows={8}
      onChange={(nextValue) => onChange((nextValue as Record<string, unknown>) || {})}
    />
  )
}

export function SchemaConfigField({ fieldKey, schema, value, required, onChange }: SchemaConfigFieldProps) {
  const { t } = useTranslation()
  const label = `${schema.title || toReadableLabel(fieldKey)}${required ? ' *' : ''}`
  const helper = schema.description
  const schemaTypes = getSchemaTypes(schema.type)
  const isEnum = Array.isArray(schema.enum) && schema.enum.length > 0
  const isBoolean = schemaTypes.includes('boolean')
  const isInteger = schemaTypes.includes('integer')
  const isNumber = schemaTypes.includes('number') || isInteger
  const isObjectLike = schemaTypes.includes('object') || schemaTypes.includes('array')
  const isCodeEditor = schema['x-ui']?.widget === 'code'
  const [codeExpanded, setCodeExpanded] = useState(false)

  if (isEnum) {
    const options = schema.enum || []
    const selectedValue = value !== undefined ? String(value) : (schema.default !== undefined ? String(schema.default) : '')

    return (
      <Field label={label} helper={helper}>
        <select
          value={selectedValue}
          onChange={(e: ChangeEvent<HTMLSelectElement>) => {
            const rawValue = e.target.value
            const typedValue = options.find((option) => String(option) === rawValue)
            onChange(typedValue ?? rawValue)
          }}
          className={CALM_CONTROL_SELECT_CLASSNAME}
        >
          <option value="">{t('processorEditor.schema.select')}</option>
          {options.map((option) => (
            <option key={String(option)} value={String(option)}>
              {String(option)}
            </option>
          ))}
        </select>
      </Field>
    )
  }

  if (isBoolean) {
    return (
      <Field label={label} helper={helper}>
        <label className="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            checked={Boolean(value ?? schema.default ?? false)}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.checked)}
            className="rounded border-ide-border accent-ide-accent"
          />
          <span className="text-sm text-ide-text">{t('processorEditor.schema.enabled')}</span>
        </label>
      </Field>
    )
  }

  if (isNumber) {
    return (
      <Field label={label} helper={helper}>
        <input
          type="number"
          min={schema.minimum}
          max={schema.maximum}
          value={(value as number | string | undefined) ?? (schema.default as number | string | undefined) ?? ''}
          onChange={(e: ChangeEvent<HTMLInputElement>) => {
            const raw = e.target.value
            if (raw === '') {
              onChange(undefined)
              return
            }
            const parsed = isInteger ? parseInt(raw, 10) : parseFloat(raw)
            if (!Number.isNaN(parsed)) {
              onChange(parsed)
            }
          }}
          className={CALM_CONTROL_FIELD_CLASSNAME}
        />
      </Field>
    )
  }

  if (isCodeEditor) {
    const codeValue = typeof value === 'string' ? value : String(value ?? schema.default ?? '')
    return (
      <Field
        label={label}
        helper={helper}
        action={(
          <ExpandEditorButton
            onClick={() => setCodeExpanded(true)}
            title={t('common.expandEditor')}
          />
        )}
      >
        <textarea
          rows={10}
          value={codeValue}
          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => onChange(e.target.value)}
          className={CALM_CONTROL_CODE_TEXTAREA_CLASSNAME}
        />
        <ExpandedEditorModal
          open={codeExpanded}
          onClose={() => setCodeExpanded(false)}
          title={label}
          subtitle={helper}
          closeLabel={t('common.close')}
        >
          <textarea
            value={codeValue}
            onChange={(e: ChangeEvent<HTMLTextAreaElement>) => onChange(e.target.value)}
            rows={24}
            className="input h-full min-h-[460px] resize-none font-mono text-sm leading-relaxed"
          />
        </ExpandedEditorModal>
      </Field>
    )
  }

  if (isObjectLike) {
    return (
      <JsonConfigEditor
        label={label}
        helper={helper}
        value={value ?? schema.default}
        strictJson={!schemaTypes.includes('string')}
        rows={8}
        onChange={onChange}
      />
    )
  }

  return (
    <Field label={label} helper={helper}>
      <input
        type="text"
        value={typeof value === 'string' ? value : String(value ?? schema.default ?? '')}
        onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
        className={CALM_CONTROL_FIELD_CLASSNAME}
      />
    </Field>
  )
}
