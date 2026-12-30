import { createContext, useCallback, useContext, useEffect, useId, useMemo, useState, type ChangeEvent } from 'react'
import { Braces, CircleHelp, Plus, Route, Trash2 } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../locales'
import RawJsonConfigEditor, { buildRawJsonConfigEditorLabels } from '../common/RawJsonConfigEditor'
import {
  SYSTEM_ONE_DEFAULT_CONFIG,
  SYSTEM_ONE_PRESETS,
  canonicalizeSystemOneConfig,
  createSystemOneQuestion,
  normalizeSystemOneConfig,
  validateSystemOneConfig,
  type SystemOneConfig,
  type SystemOneContent,
  type SystemOneQuestion,
  type SystemOneQuestionType,
} from './systemOneConfig'

interface SystemOneConfigEditorProps {
  value: Record<string, unknown> | undefined
  onChange: (nextValue: Record<string, unknown>) => void
  onOpenConnectors?: () => void
  onValidityChange?: (valid: boolean) => void
}

interface JsonValueEditorProps {
  value: SystemOneContent | null
  onChange: (value: SystemOneContent | null) => void
  allowNull?: boolean
  label: string
}

type JsonValueMode = 'text' | 'json' | 'null'
const DraftValidity = createContext<(id: string, valid: boolean) => void>(() => {})

function modeForValue(value: SystemOneContent | null, allowNull: boolean): JsonValueMode {
  if (allowNull && value === null) return 'null'
  return typeof value === 'string' ? 'text' : 'json'
}

function isSystemOneContent(value: unknown): value is SystemOneContent {
  return typeof value === 'string'
    || Array.isArray(value)
    || (typeof value === 'object' && value !== null)
}

function JsonValueEditor({ value, onChange, allowNull = false, label }: JsonValueEditorProps) {
  const { t } = useTranslation()
  const mode = modeForValue(value, allowNull)
  const draftId = useId()
  const reportValidity = useContext(DraftValidity)
  useEffect(() => () => reportValidity(draftId, true), [draftId, reportValidity])
  const [jsonDraft, setJsonDraft] = useState(mode === 'json' ? JSON.stringify(value, null, 2) : '')
  const [jsonError, setJsonError] = useState<string | null>(null)

  const valueJson = JSON.stringify(value, null, 2)
  useEffect(() => {
    if (mode === 'json') setJsonDraft(valueJson)
    setJsonError(null)
    reportValidity(draftId, true)
  }, [draftId, mode, reportValidity, valueJson])

  const changeMode = (nextMode: JsonValueMode) => {
    if (nextMode === mode) return
    reportValidity(draftId, true)
    if (nextMode === 'null') onChange(null)
    if (nextMode === 'text') onChange(typeof value === 'string' ? value : '')
    if (nextMode === 'json') onChange(typeof value === 'string' ? { text: value } : value ?? {})
  }

  const applyJson = (draft: string) => {
    try {
      const parsed = JSON.parse(draft) as unknown
      if (parsed === null && allowNull) {
        onChange(null)
        setJsonError(null)
        reportValidity(draftId, true)
        return
      }
      if (!isSystemOneContent(parsed)) throw new Error('unsupported content')
      onChange(parsed)
      setJsonError(null)
      reportValidity(draftId, true)
    } catch {
      reportValidity(draftId, false)
      setJsonError(t('processorEditor.systemOne.invalidJsonValue'))
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-medium text-ide-text">{label}</span>
        <div className="inline-flex rounded-md border border-ide-border bg-ide-bg p-0.5">
          <button type="button" onClick={() => changeMode('text')} className={clsx('rounded px-2 py-1 text-[10px]', mode === 'text' ? 'bg-ide-control-bg text-ide-text' : 'text-ide-muted')}>{t('processorEditor.systemOne.valueModes.text')}</button>
          <button type="button" onClick={() => changeMode('json')} className={clsx('rounded px-2 py-1 text-[10px]', mode === 'json' ? 'bg-ide-control-bg text-ide-text' : 'text-ide-muted')}>{t('processorEditor.systemOne.valueModes.structured')}</button>
          {allowNull && <button type="button" onClick={() => changeMode('null')} className={clsx('rounded px-2 py-1 text-[10px]', mode === 'null' ? 'bg-ide-control-bg text-ide-text' : 'text-ide-muted')}>{t('processorEditor.systemOne.valueModes.null')}</button>}
        </div>
      </div>
      {mode === 'text' && (
        <textarea
          aria-label={label}
          value={typeof value === 'string' ? value : ''}
          rows={2}
          onChange={(event) => onChange(event.target.value)}
          className="calm-focus-field w-full resize-y rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-sm text-ide-text focus:outline-none"
        />
      )}
      {mode === 'json' && (
        <>
          <textarea
            value={jsonDraft}
            rows={4}
            aria-label={label}
            aria-invalid={Boolean(jsonError)}
            onChange={(event) => { setJsonDraft(event.target.value); applyJson(event.target.value) }}
            className="calm-focus-field w-full resize-y rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 font-mono text-xs text-ide-text focus:outline-none"
          />
          {jsonError && <p className="text-xs text-[var(--status-danger-text)]">{jsonError}</p>}
        </>
      )}
      {mode === 'null' && <p className="text-xs text-ide-muted">{t('processorEditor.systemOne.nullDescription')}</p>}
    </div>
  )
}

function KeyNameEditor({ value, label, onCommit }: { value: string; label: string; onCommit: (next: string) => boolean }) {
  const id = useId()
  const reportValidity = useContext(DraftValidity)
  useEffect(() => () => reportValidity(id, true), [id, reportValidity])
  return <input
    defaultValue={value}
    aria-label={label}
    onChange={(event) => reportValidity(id, event.target.value === value)}
    onBlur={(event) => {
      if (!event.target.value.trim() || !onCommit(event.target.value)) event.target.value = value
      reportValidity(id, true)
    }}
    className="calm-focus-field w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-sm text-ide-text focus:outline-none"
  />
}

function nextQuestionId(questions: Record<string, SystemOneQuestion>, type: SystemOneQuestionType): string {
  let index = 1
  let candidate = `${type}_${index}`
  while (Object.prototype.hasOwnProperty.call(questions, candidate)) {
    index += 1
    candidate = `${type}_${index}`
  }
  return candidate
}

function QuestionEditor({
  questionId,
  question,
  onRename,
  onChange,
  onRemove,
}: {
  questionId: string
  question: SystemOneQuestion
  onRename: (nextId: string) => boolean
  onChange: (nextQuestion: SystemOneQuestion) => void
  onRemove: () => void
}) {
  const { t } = useTranslation()

  const setType = (type: SystemOneQuestionType) => {
    if (type === question.type) return
    onChange(createSystemOneQuestion(type))
  }

  return (
    <div className="space-y-4 py-5">
      <div className="flex flex-wrap items-start gap-3">
        <label className="min-w-[180px] flex-1 space-y-1">
          <span className="text-[10px] font-bold uppercase tracking-wide text-ide-muted">{t('processorEditor.systemOne.questionId')}</span>
          <KeyNameEditor value={questionId} label={t('processorEditor.systemOne.questionId')} onCommit={onRename} />
        </label>
        <label className="w-36 space-y-1">
          <span className="text-[10px] font-bold uppercase tracking-wide text-ide-muted">{t('processorEditor.systemOne.questionType')}</span>
          <select value={question.type} onChange={(event) => setType(event.target.value as SystemOneQuestionType)} className="calm-focus-field w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-sm text-ide-text focus:outline-none">
            <option value="choice">Choice</option>
            <option value="score">Score</option>
            <option value="noul">Noul</option>
          </select>
        </label>
        <button type="button" onClick={onRemove} className="mt-5 rounded-lg p-2 text-ide-muted hover:bg-[var(--status-danger-surface)] hover:text-[var(--status-danger-text)]" aria-label={t('processorEditor.systemOne.removeQuestion')}><Trash2 size={16} /></button>
      </div>

      <JsonValueEditor
        label={t('processorEditor.systemOne.instructions')}
        value={question.instructions}
        onChange={(instructions) => {
          if (instructions === null) return
          onChange({ ...question, instructions } as SystemOneQuestion)
        }}
      />

      {question.type === 'choice' && (
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-3">
            <div>
              <h4 className="text-xs font-semibold text-ide-text">{t('processorEditor.systemOne.choiceOptions')}</h4>
              <p className="text-[11px] text-ide-muted">{t('processorEditor.systemOne.choiceHint')}</p>
            </div>
            <button type="button" onClick={() => {
              let index = 1
              while (Object.prototype.hasOwnProperty.call(question.criteria, `option_${index}`)) index += 1
              const key = `option_${index}`
              onChange({ ...question, criteria: { ...question.criteria, [key]: null } })
            }} className="inline-flex items-center gap-1 rounded-lg border border-ide-border px-2 py-1 text-xs text-ide-text hover:bg-ide-hover"><Plus size={12} />{t('common.add')}</button>
          </div>
          {Object.entries(question.criteria).map(([option, description], index) => (
            <div key={option} className="grid items-start gap-3 py-1 md:grid-cols-[180px_minmax(0,1fr)_auto]">
              <KeyNameEditor value={option} label={t('processorEditor.systemOne.optionName')} onCommit={(nextName) => {
                if (nextName === option) return true
                if (Object.prototype.hasOwnProperty.call(question.criteria, nextName)) return false
                const entries = Object.entries(question.criteria)
                entries[index] = [nextName, description]
                onChange({ ...question, criteria: Object.fromEntries(entries) })
                return true
              }} />
              <JsonValueEditor label={t('processorEditor.systemOne.optionDescription')} value={description} allowNull onChange={(nextDescription) => onChange({ ...question, criteria: { ...question.criteria, [option]: nextDescription } })} />
              <button type="button" onClick={() => onChange({ ...question, criteria: Object.fromEntries(Object.entries(question.criteria).filter(([key]) => key !== option)) })} className="self-start rounded-lg p-2 text-ide-muted hover:text-[var(--status-danger-text)]" aria-label={t('modelCompat.remove')}><Trash2 size={14} /></button>
            </div>
          ))}
        </div>
      )}

      {question.type === 'score' && (
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-3">
            <div>
              <h4 className="text-xs font-semibold text-ide-text">{t('processorEditor.systemOne.scoreLevels')}</h4>
              <p className="text-[11px] text-ide-muted">{t('processorEditor.systemOne.scoreHint')}</p>
            </div>
            <button type="button" disabled={question.criteria.length >= 10} onClick={() => onChange({ ...question, criteria: [...question.criteria, `Level ${question.criteria.length}`] })} className="inline-flex items-center gap-1 rounded-lg border border-ide-border px-2 py-1 text-xs text-ide-text hover:bg-ide-hover disabled:opacity-40"><Plus size={12} />{t('common.add')}</button>
          </div>
          {question.criteria.map((criterion, index) => (
            <div key={index} className="grid gap-2 md:grid-cols-[36px_minmax(0,1fr)_auto]">
              <span className="flex h-9 items-center justify-center rounded-lg border border-ide-border bg-ide-panel font-mono text-xs text-ide-muted">{index}</span>
              <JsonValueEditor label={t('processorEditor.systemOne.scoreLevel', { index })} value={criterion} onChange={(nextCriterion) => {
                if (nextCriterion === null) return
                const criteria = [...question.criteria]
                criteria[index] = nextCriterion
                onChange({ ...question, criteria })
              }} />
              <button type="button" disabled={question.criteria.length <= 2} onClick={() => onChange({ ...question, criteria: question.criteria.filter((_, criterionIndex) => criterionIndex !== index) })} className="self-start rounded-lg p-2 text-ide-muted hover:text-[var(--status-danger-text)] disabled:opacity-30" aria-label={t('modelCompat.remove')}><Trash2 size={14} /></button>
            </div>
          ))}
        </div>
      )}

      {question.type === 'noul' && (
        <div className="space-y-3">
          <div>
            <h4 className="text-xs font-semibold text-ide-text">{t('processorEditor.systemOne.noulCriteria')}</h4>
            <p className="text-[11px] text-ide-muted">{t('processorEditor.systemOne.noulHint')}</p>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <JsonValueEditor label={t('processorEditor.systemOne.trueDescription')} value={question.criteria?.true ?? null} allowNull onChange={(nextValue) => onChange({ ...question, criteria: { ...question.criteria, true: nextValue } })} />
            <JsonValueEditor label={t('processorEditor.systemOne.falseDescription')} value={question.criteria?.false ?? null} allowNull onChange={(nextValue) => onChange({ ...question, criteria: { ...question.criteria, false: nextValue } })} />
          </div>
        </div>
      )}
    </div>
  )
}

export default function SystemOneConfigEditor({ value, onChange, onOpenConnectors, onValidityChange }: SystemOneConfigEditorProps) {
  const [invalidDrafts, setInvalidDrafts] = useState<Set<string>>(new Set())
  const reportValidity = useCallback((id: string, valid: boolean) => setInvalidDrafts((previous) => {
    if (previous.has(id) === !valid) return previous
    const next = new Set(previous)
    if (valid) next.delete(id)
    else next.add(id)
    return next
  }), [])
  const { t } = useTranslation()
  const rawJsonLabels = useMemo(() => buildRawJsonConfigEditorLabels(t), [t])
  const reportRawDraft = useCallback((dirty: boolean) => reportValidity('raw-config', !dirty), [reportValidity])
  const config = useMemo(() => normalizeSystemOneConfig(value), [value])
  const issues = useMemo(() => validateSystemOneConfig(value, t), [value, t])

  useEffect(() => { onValidityChange?.(invalidDrafts.size === 0 && issues.length === 0) }, [invalidDrafts, issues.length, onValidityChange])
  const rawQuestions = value?.questions && typeof value.questions === 'object' && !Array.isArray(value.questions)
    ? value.questions as Record<string, SystemOneQuestion> : config.questions
  const update = (patch: Partial<SystemOneConfig>) => onChange({ ...(value ?? SYSTEM_ONE_DEFAULT_CONFIG), ...patch })
  const updateQuestion = (questionId: string, nextQuestion: SystemOneQuestion) => update({ questions: {
    ...rawQuestions,
    [questionId]: rawQuestions[questionId]?.type === nextQuestion.type
      ? { ...rawQuestions[questionId], ...nextQuestion } as SystemOneQuestion : nextQuestion,
  } })

  const applyPreset = (presetConfig: SystemOneConfig) => onChange(structuredClone(presetConfig) as unknown as Record<string, unknown>)
  const applyRawConfig = (nextValue: Record<string, unknown>) => onChange(nextValue)

  return (
    <DraftValidity.Provider value={reportValidity}>
    <div className="space-y-6">
      <div className="py-1">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-ide-border bg-ide-control-bg text-ide-accent"><Route size={20} /></div>
            <div>
              <h3 className="text-sm font-semibold text-ide-text">{t('processorEditor.systemOne.title')}</h3>
              <p className="mt-1 max-w-2xl text-xs text-ide-muted">{t('processorEditor.systemOne.description')}</p>
            </div>
          </div>
          {onOpenConnectors && <button type="button" onClick={onOpenConnectors} className="rounded-lg border border-ide-border px-3 py-2 text-xs font-medium text-ide-text hover:bg-ide-hover">{t('processorEditor.systemOne.openConnectors')}</button>}
        </div>
        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          {[['provider', config.provider], ['connector_id', config.connector_id]].map(([label, identity]) => <div key={label} className="rounded-lg border border-ide-border/60 bg-ide-bg px-3 py-2"><div className="text-[10px] uppercase tracking-wide text-ide-muted">{label}</div><div className="mt-1 font-mono text-xs text-ide-text">{identity}</div></div>)}
        </div>
        <label className="mt-3 block text-xs text-ide-muted">{t('processorEditor.systemOne.model')}
          <input aria-label={t('processorEditor.systemOne.model')} value={config.model} onChange={(event) => update({ model: event.target.value })} className="calm-focus-field mt-1 w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 font-mono text-sm text-ide-text" />
        </label>
        <p className="mt-3 text-[11px] text-ide-muted">{t('processorEditor.systemOne.connectorHint')}</p>
      </div>

      <div className="space-y-3">
        <div>
          <h3 className="text-xs font-bold uppercase tracking-wide text-ide-text">{t('processorEditor.systemOne.presets.title')}</h3>
          <p className="mt-1 text-xs text-ide-muted">{t('processorEditor.systemOne.presets.description')}</p>
        </div>
        <div className="grid gap-3 md:grid-cols-3">
          {SYSTEM_ONE_PRESETS.map((preset) => (
            <button key={preset.id} type="button" onClick={() => applyPreset(preset.config)} className="rounded-lg px-3 py-3 text-left transition-colors hover:bg-ide-hover focus-visible:outline focus-visible:outline-ide-accent">
              <div className="text-sm font-semibold text-ide-text">{t(preset.nameKey as never)}</div>
              <div className="mt-1 text-xs text-ide-muted">{t(preset.descriptionKey as never)}</div>
            </button>
          ))}
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <label className="space-y-1">
          <span className="text-xs font-medium text-ide-text">{t('processorEditor.systemOne.stateSource')}</span>
          <select value={config.state_source} onChange={(event: ChangeEvent<HTMLSelectElement>) => {
            const stateSource = event.target.value as SystemOneConfig['state_source']
            const next = { ...(value ?? SYSTEM_ONE_DEFAULT_CONFIG), state_source: stateSource } as Record<string, unknown>
            if (stateSource === 'input') delete next.state
            if (stateSource === 'override' && next.state === undefined) next.state = ''
            onChange(next)
          }} className="calm-focus-field w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-sm text-ide-text focus:outline-none">
            <option value="input">{t('processorEditor.systemOne.stateSources.input')}</option>
            <option value="override">{t('processorEditor.systemOne.stateSources.override')}</option>
          </select>
          <p className="text-[11px] text-ide-muted">{config.state_source === 'input' ? t('processorEditor.systemOne.inputStateHint') : t('processorEditor.systemOne.overrideStateHint')}</p>
        </label>
        <label className="space-y-1">
          <span className="text-xs font-medium text-ide-text">{t('processorEditor.systemOne.timeout')}</span>
          <input type="number" min={1} max={60} step={1} value={config.timeout} onChange={(event) => update({ timeout: Number(event.target.value) })} className="calm-focus-field w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-sm text-ide-text focus:outline-none" />
          <p className="text-[11px] text-ide-muted">{t('processorEditor.systemOne.timeoutHint')}</p>
        </label>
      </div>

      {config.state_source === 'override' && (
        <JsonValueEditor label={t('processorEditor.systemOne.overrideState')} value={config.state ?? ''} onChange={(state) => {
          if (state === null) return
          update({ state })
        }} />
      )}

      <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-xs font-bold uppercase tracking-wide text-ide-text">{t('processorEditor.systemOne.questions')}</h3>
            <p className="mt-1 text-xs text-ide-muted">{t('processorEditor.systemOne.questionsHint')}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            {(['choice', 'score', 'noul'] as const).map((type) => <button key={type} type="button" onClick={() => {
              const questionId = nextQuestionId(rawQuestions, type)
              update({ questions: { ...rawQuestions, [questionId]: createSystemOneQuestion(type) } })
            }} className="inline-flex items-center gap-1 rounded-lg border border-ide-border px-2.5 py-1.5 text-xs text-ide-text hover:bg-ide-hover"><Plus size={12} />{type === 'noul' ? 'Noul' : type[0].toUpperCase() + type.slice(1)}</button>)}
          </div>
        </div>

        {Object.entries(config.questions).map(([questionId, question]) => (
          <QuestionEditor
            key={questionId}
            questionId={questionId}
            question={question}
            onRename={(nextId) => {
              if (nextId === questionId) return true
              if (!nextId.trim() || Object.prototype.hasOwnProperty.call(rawQuestions, nextId)) return false
              const entries = Object.entries(rawQuestions).map(([id, existingQuestion]) => id === questionId ? [nextId, existingQuestion] : [id, existingQuestion])
              update({ questions: Object.fromEntries(entries) })
              return true
            }}
            onChange={(nextQuestion) => updateQuestion(questionId, nextQuestion)}
            onRemove={() => update({ questions: Object.fromEntries(Object.entries(rawQuestions).filter(([id]) => id !== questionId)) })}
          />
        ))}
      </div>

      {issues.length > 0 && (
        <div className="rounded-xl border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] p-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-[var(--status-danger-text)]"><CircleHelp size={16} />{t('processorEditor.systemOne.validationTitle')}</div>
          <ul className="mt-2 space-y-1 text-xs text-[var(--status-danger-text)]">
            {issues.map((issue, index) => <li key={`${issue.path}-${index}`}><span className="font-mono">{issue.path}</span>: {issue.message}</li>)}
          </ul>
        </div>
      )}

      <RawJsonConfigEditor
        value={value || (SYSTEM_ONE_DEFAULT_CONFIG as unknown as Record<string, unknown>)}
        onApply={applyRawConfig}
        onDraftStateChange={reportRawDraft}
        title={t('processorEditor.systemOne.rawTitle')}
        description={t('processorEditor.systemOne.rawDescription')}
        labels={rawJsonLabels}
        rows={18}
      />

      <div className="flex items-start gap-2 py-2 text-xs text-ide-muted">
        <Braces size={14} className="mt-0.5 shrink-0" />
        <span>{t('processorEditor.systemOne.rawPreservationHint')}</span>
      </div>
    </div>
    </DraftValidity.Provider>
  )
}

export function assertSystemOneConfigForSave(value: unknown): SystemOneConfig {
  return canonicalizeSystemOneConfig(value)
}
