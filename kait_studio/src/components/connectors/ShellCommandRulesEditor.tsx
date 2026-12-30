import { useState, type ChangeEvent, type KeyboardEvent } from 'react'
import { ListChecks, Plus, Trash2 } from 'lucide-react'
import clsx from 'clsx'
import { useTranslation } from '../../locales'
import { ConnectorErrorAlert } from './shared/ConnectorErrorAlert'
import {
  MAX_SHELL_COMMAND_RULES,
  SHELL_COMMAND_RULE_EFFECTS,
  normalizeShellCommandRulePattern,
  withShellCommandRuleEffect,
  type ShellCommandRule,
  type ShellCommandRuleEffect,
} from './shared/shellCommandRules'

type EditorError = 'empty' | 'wildcard' | 'duplicate' | 'limit'

interface ShellCommandRulesEditorProps {
  rules: ShellCommandRule[]
  onChange: (rules: ShellCommandRule[]) => void
  disabled?: boolean
}

export function ShellCommandRulesEditor({ rules, onChange, disabled = false }: ShellCommandRulesEditorProps) {
  const { t } = useTranslation()
  const [effect, setEffect] = useState<ShellCommandRuleEffect>('allow')
  const [draft, setDraft] = useState('')
  const [error, setError] = useState<EditorError | null>(null)

  const handleAdd = () => {
    const normalized = normalizeShellCommandRulePattern(draft)
    if (!normalized.ok) {
      setError(normalized.error)
      return
    }
    if (rules.some((rule) => rule.pattern === normalized.pattern && rule.effect === effect)) {
      setError('duplicate')
      return
    }
    if (rules.length >= MAX_SHELL_COMMAND_RULES) {
      setError('limit')
      return
    }
    onChange([...rules, { pattern: normalized.pattern, effect }])
    setDraft('')
    setError(null)
  }

  return (
    <div className={clsx('settings-group mb-4', disabled && 'opacity-50 pointer-events-none')}>
      <div className="settings-row">
        <div className="settings-row-icon settings-row-icon--subtle">
          <ListChecks size={16} />
        </div>
        <div className="settings-row-content">
          <div className="settings-row-title">{t('terminalConnector.commandRules.title')}</div>
          <div className="settings-row-subtitle">{t('terminalConnector.commandRules.subtitle')}</div>
        </div>
      </div>

      {rules.length === 0 ? (
        <div className="settings-empty">{t('terminalConnector.commandRules.empty')}</div>
      ) : (
        rules.map((rule, index) => (
          <div key={`${rule.effect}:${rule.pattern}`} className="settings-path-item">
            <select
              value={rule.effect}
              onChange={(e: ChangeEvent<HTMLSelectElement>) =>
                onChange(withShellCommandRuleEffect(rules, index, e.target.value as ShellCommandRuleEffect))
              }
              disabled={disabled}
              className="settings-select"
              aria-label={t('terminalConnector.commandRules.title')}
            >
              {SHELL_COMMAND_RULE_EFFECTS.map((value) => (
                <option key={value} value={value}>
                  {t(`terminalConnector.commandRules.effects.${value}`)}
                </option>
              ))}
            </select>
            <span className="settings-path-text font-mono">{rule.pattern}</span>
            <button
              onClick={() => onChange(rules.filter((_, itemIndex) => itemIndex !== index))}
              disabled={disabled}
              className="settings-path-remove"
              aria-label={t('terminalConnector.commandRules.remove')}
            >
              <Trash2 size={14} />
            </button>
          </div>
        ))
      )}

      <div className="settings-add-row">
        <select
          value={effect}
          onChange={(e: ChangeEvent<HTMLSelectElement>) => setEffect(e.target.value as ShellCommandRuleEffect)}
          disabled={disabled}
          className="settings-select"
          aria-label={t('terminalConnector.commandRules.title')}
        >
          {SHELL_COMMAND_RULE_EFFECTS.map((value) => (
            <option key={value} value={value}>
              {t(`terminalConnector.commandRules.effects.${value}`)}
            </option>
          ))}
        </select>
        <input
          type="text"
          value={draft}
          onChange={(e: ChangeEvent<HTMLInputElement>) => {
            setDraft(e.target.value)
            setError(null)
          }}
          onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => e.key === 'Enter' && handleAdd()}
          placeholder={t('terminalConnector.commandRules.placeholder')}
          disabled={disabled}
          className="settings-input flex-1 font-mono"
        />
        <button
          onClick={handleAdd}
          disabled={disabled || !draft.trim()}
          className="settings-add-btn"
          aria-label={t('terminalConnector.commandRules.add')}
        >
          <Plus size={16} />
        </button>
      </div>
      <ConnectorErrorAlert message={error ? t(`terminalConnector.commandRules.errors.${error}`) : null} />
    </div>
  )
}
