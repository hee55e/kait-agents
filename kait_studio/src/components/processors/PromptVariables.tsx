import { useId, useState, type RefObject } from 'react'
import { useTranslation } from '../../locales'

export interface PromptVariablePolicy {
  enabled?: boolean
  disabled?: string[]
}

const VARIABLES = [
  { key: 'speaker.username', alias: 'user', policyKey: 'speaker.display_name', example: 'Alex' },
  { key: 'speaker.display_name', alias: 'speaker.display_name', policyKey: 'speaker.display_name', example: '김하늘' },
  { key: 'assistant.display_name', alias: 'AI', policyKey: 'assistant.display_name', example: 'Aria' },
] as const

const VARIABLE_SETTINGS = [
  { key: 'speaker.display_name', label: 'speaker', tokens: '{{user}} · {{speaker.display_name}}' },
  { key: 'assistant.display_name', label: 'assistant', tokens: '{{AI}}' },
] as const

const REFERENCE = /(?<!\{)\{\{[ \t]*([\w.]+)[ \t]*\}\}(?!\})/g
const findVariable = (key: string) => VARIABLES.find(variable => variable.key === key || variable.alias === key)

export function PromptVariableSettings({ policy, onChange }: {
  policy?: PromptVariablePolicy
  onChange: (value: PromptVariablePolicy) => void
}) {
  const { t } = useTranslation()
  const title = useId()
  const enabled = policy?.enabled !== false
  const disabled = Array.isArray(policy?.disabled) ? policy.disabled : []

  return (
    <section aria-labelledby={title} className="space-y-3 text-sm leading-relaxed">
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-44">
          <label id={title} htmlFor={`${title}-enabled`} className="font-semibold text-ide-text">{t('processorEditor.promptVariables.title')}</label>
          <p className="mt-1 text-ide-muted">{t('processorEditor.promptVariables.summary')}</p>
        </div>
        <input id={`${title}-enabled`} type="checkbox" role="switch" className="mt-1 size-4 accent-[var(--color-accent)]" checked={enabled} onChange={event => onChange({ ...policy, enabled: event.target.checked })} />
      </div>
      <details className="space-y-3">
        <summary className="w-fit cursor-pointer font-medium text-ide-text">{t('processorEditor.promptVariables.details')}</summary>
        <fieldset disabled={!enabled} className="min-w-0 space-y-3 disabled:opacity-60">
          <legend className="sr-only">{t('processorEditor.promptVariables.details')}</legend>
          {VARIABLE_SETTINGS.map(variable => (
            <label key={variable.key} className="flex min-w-0 items-start gap-2 text-ide-text">
              <input type="checkbox" className="mt-1 size-4 shrink-0 accent-[var(--color-accent)]" checked={!disabled.includes(variable.key)} onChange={event => onChange({ ...policy, disabled: event.target.checked ? disabled.filter(key => key !== variable.key) : [...disabled, variable.key] })} />
              <span className="min-w-0">
                {t(`processorEditor.promptVariables.${variable.label}`)} <code className="break-all text-ide-muted">{variable.tokens}</code>
                <span className="block text-ide-muted">{t(`processorEditor.promptVariables.${variable.label}Source`)}</span>
              </span>
            </label>
          ))}
        </fieldset>
      </details>
      <details className="space-y-2 text-ide-muted">
        <summary className="w-fit cursor-pointer font-medium text-ide-text">{t('processorEditor.promptVariables.help')}</summary>
        <p>{t('processorEditor.promptVariables.explanation')}</p>
        <p>{t('processorEditor.promptVariables.scope')}</p>
        <p>{t('processorEditor.promptVariables.cache')}</p>
      </details>
    </section>
  )
}

export function PromptVariableAuthoring({ value, policy, inputRef, onChange }: {
  value: string
  policy?: PromptVariablePolicy
  inputRef: RefObject<HTMLTextAreaElement | null>
  onChange: (value: string) => void
}) {
  const { t } = useTranslation()
  const [preview, setPreview] = useState(false)
  const disabled = Array.isArray(policy?.disabled) ? policy.disabled : []
  const available = policy?.enabled !== false
    ? VARIABLES.filter(variable => !disabled.includes(variable.policyKey) && !disabled.includes(variable.key))
    : []
  const hasReference = Array.from(value.matchAll(REFERENCE)).some(([, key]) => findVariable(key))
  if (!available.length && !hasReference) return null

  function insert(alias: string) {
    const input = inputRef.current
    if (!input) return
    const start = input.selectionStart
    const end = input.selectionEnd
    const token = `{{${alias}}}`
    onChange(value.slice(0, start) + token + value.slice(end))
    requestAnimationFrame(() => {
      if (inputRef.current !== input) return
      input.focus()
      input.setSelectionRange(start + token.length, start + token.length)
    })
  }

  return (
    <div className="mt-2 space-y-2 text-sm leading-relaxed">
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        {available.length > 0 && <span className="text-ide-muted">{t('processorEditor.promptVariables.insert')}</span>}
        {available.map(variable => (
          <button className="settings-action-btn px-2 py-1 font-mono" type="button" key={variable.key} onClick={() => insert(variable.alias)}>{`{{${variable.alias}}}`}</button>
        ))}
        {hasReference && <button type="button" className="settings-action-btn px-2 py-1" aria-expanded={preview} onClick={() => setPreview(open => !open)}>{t('processorEditor.promptVariables.preview')}</button>}
      </div>
      {preview && hasReference && (
        <div className="min-w-0 space-y-1 text-ide-muted">
          <p>{t('processorEditor.promptVariables.previewHint')}</p>
          <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words font-sans text-ide-text">
            {value.replace(REFERENCE, (token, key: string) => {
              const variable = findVariable(key)
              return variable && available.includes(variable) ? variable.example : token
            })}
          </pre>
        </div>
      )}
    </div>
  )
}
