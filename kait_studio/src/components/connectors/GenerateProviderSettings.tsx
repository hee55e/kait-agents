import { useEffect, useMemo, useState } from 'react'
import { CircleDashed, Info, RotateCcw, SlidersHorizontal } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../locales'
import {
  toNonEmptyString,
  type GenerateCapabilityRow,
  type GenerateEngineOptions,
  type GenerateSelectedOptionField,
  type GenerateSlot,
} from './shared/generateContract'

import { OPENAI_IMAGE_ENGINE_ID, isOpenAIImageOAuthMode, type GenerateOpenAIAuthMode } from './shared/generateBindingEditor'
import { isOpenAIAudioEngine } from './shared/openAIAudioEngines'

const COMMON_FIELD_ORDER = [
  'model',
  'aspect_ratio',
  'ratio',
  'size',
  'resolution',
  'quality',
  'count',
  'n',
  'number_of_images',
  'number_of_videos',
  'duration_seconds',
  'output_format',
  'format',
] as const

const COMMON_FIELD_LABEL_KEYS: Record<string, TranslationKey> = {
  model: 'generateConnector.commonSettings.fields.model',
  aspect_ratio: 'generateConnector.commonSettings.fields.aspectRatio',
  ratio: 'generateConnector.commonSettings.fields.ratio',
  size: 'generateConnector.commonSettings.fields.size',
  resolution: 'generateConnector.commonSettings.fields.resolution',
  quality: 'generateConnector.commonSettings.fields.quality',
  count: 'generateConnector.commonSettings.fields.count',
  n: 'generateConnector.commonSettings.fields.count',
  number_of_images: 'generateConnector.commonSettings.fields.imageCount',
  number_of_videos: 'generateConnector.commonSettings.fields.videoCount',
  duration_seconds: 'generateConnector.commonSettings.fields.durationSeconds',
  duration: 'generateConnector.commonSettings.fields.durationLegacyAlias',
  output_format: 'generateConnector.commonSettings.fields.outputFormat',
  format: 'generateConnector.commonSettings.fields.format',
}

const OWNED_TECHNICAL_KEYS = new Set([
  'auth_mode',
  'auth_method',
  'oauth_profile_id',
  'oauth_profile',
  'oauth_responses_model',
  'models',
  'params',
  'provider_params',
  'voice_id',
])

const PROVIDER_EXTENSION_ENGINES = new Set(['xbrush', 'elevenlabs_tts'])

// OpenAI speech engines own model/voice/instructions in their dedicated block,
// so the generic schema grid must not render a second control for the same value.
const OPENAI_AUDIO_OWNED_FIELDS = new Set(['model', 'voice', 'instructions'])

const OPTION_SOURCE_LABEL_KEYS: Record<string, TranslationKey> = {
  request: 'generateConnector.commonSettings.sources.request',
  binding_set: 'generateConnector.commonSettings.sources.bindingSet',
  binding_set_operation: 'generateConnector.commonSettings.sources.operationBinding',
  route_metadata: 'generateConnector.commonSettings.sources.providerRoute',
  utcp_manual_default: 'generateConnector.commonSettings.sources.providerDefault',
}

interface GenerateProviderSettingsProps {
  slot: GenerateSlot
  engineId: string
  engineLabel: string
  rows: GenerateCapabilityRow[]
  engineOptions: GenerateEngineOptions
  baselineEngineOptions: GenerateEngineOptions
  onOptionChange: (engineId: string, optionName: string, value: unknown | undefined) => void
}

function formatFieldName(value: string): string {
  return value
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => {
      const normalized = part.toLowerCase()
      if (normalized === 'id') return 'ID'
      if (normalized === 'url') return 'URL'
      return `${part.charAt(0).toUpperCase()}${part.slice(1).toLowerCase()}`
    })
    .join(' ')
}

function formatValue(value: unknown): string {
  if (value === null) return 'null'
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

function fieldDefault(field: GenerateSelectedOptionField): unknown {
  return Object.prototype.hasOwnProperty.call(field, 'default') ? field.default : undefined
}

function resolveFieldType(field: GenerateSelectedOptionField): string {
  return field.type?.toLowerCase() || (field.enum ? 'string' : 'string')
}

function valuesEqual(left: unknown, right: unknown): boolean {
  return Object.is(left, right) || JSON.stringify(left) === JSON.stringify(right)
}

function enumToken(index: number): string {
  return `enum:${index}`
}

function resolveSourceLabel(source: string | null | undefined, t: ReturnType<typeof useTranslation>['t']): string | null {
  if (!source) return null
  const key = OPTION_SOURCE_LABEL_KEYS[source]
  return key ? t(key) : t('generateConnector.commonSettings.sources.backendResolved')
}

// OpenAI image schemas/effective values are auth-route snapshots, not engine-wide defaults.
// Missing provenance is unconfirmed too; do not infer a backend auth/default from the draft.
function capabilityMatchesDraftAuth(
  row: GenerateCapabilityRow,
  engineId: string,
  engineOptions: GenerateEngineOptions,
): boolean {
  if (engineId !== OPENAI_IMAGE_ENGINE_ID || row.slot !== 'IMAGE') return true
  const draftAuth = toNonEmptyString(engineOptions[engineId]?.auth_mode)
  return draftAuth != null && draftAuth === toNonEmptyString(row.effective_configuration?.auth_mode)
}

export interface GenerateModelPresentation {
  model: string | null
  effectiveModel: string | null
  state: 'draft' | 'saved_unconfirmed' | 'effective' | 'unverified'
}

export function resolveGenerateModelPresentation(
  rows: GenerateCapabilityRow[],
  slot: GenerateSlot,
  engineId: string,
  engineOptions: GenerateEngineOptions,
  baselineEngineOptions: GenerateEngineOptions,
): GenerateModelPresentation {
  const configuredModel = toNonEmptyString(engineOptions[engineId]?.model)
  const savedModel = toNonEmptyString(baselineEngineOptions[engineId]?.model)
  const effectiveModel = rows
    .filter((row) => row.slot === slot && (
      row.selected_engine?.engine_id === engineId || row.resolved_route?.engine_id === engineId
    ) && capabilityMatchesDraftAuth(row, engineId, engineOptions))
    .map((row) => toNonEmptyString(row.effective_configuration?.model))
    .find(Boolean) || null
  if (configuredModel) {
    if (configuredModel !== savedModel || (engineId === OPENAI_IMAGE_ENGINE_ID
      && !valuesEqual(engineOptions[engineId]?.auth_mode, baselineEngineOptions[engineId]?.auth_mode))) {
      return { model: configuredModel, effectiveModel, state: 'draft' }
    }
    if (configuredModel === effectiveModel) return { model: configuredModel, effectiveModel, state: 'effective' }
    return { model: configuredModel, effectiveModel, state: 'saved_unconfirmed' }
  }
  if (effectiveModel) return { model: effectiveModel, effectiveModel, state: 'effective' }
  return { model: null, effectiveModel: null, state: 'unverified' }
}

export function resolveGenerateSchemaFieldNames(rows: GenerateCapabilityRow[], engineId: string): Set<string> {
  if (PROVIDER_EXTENSION_ENGINES.has(engineId)) return new Set()
  const names = new Set<string>()
  rows.forEach((row) => {
    if (row.selected_engine?.engine_id !== engineId && row.resolved_route?.engine_id !== engineId) return
    Object.keys(row.selected_options?.fields || {}).forEach((name) => names.add(name))
  })
  return names
}

function GenerateProviderSettings({
  slot,
  engineId,
  engineLabel,
  rows,
  engineOptions,
  baselineEngineOptions,
  onOptionChange,
}: GenerateProviderSettingsProps) {
  const { t } = useTranslation()
  const [customModelEditor, setCustomModelEditor] = useState<string | null>(null)
  useEffect(() => setCustomModelEditor(null), [engineId, baselineEngineOptions])
  const relevantRows = useMemo(() => rows.filter((row) => row.slot === slot && (
    row.selected_engine?.engine_id === engineId || row.resolved_route?.engine_id === engineId
  )), [engineId, rows, slot])
  const confirmedRows = useMemo(() => relevantRows.filter((row) => (
    capabilityMatchesDraftAuth(row, engineId, engineOptions)
  )), [engineId, engineOptions, relevantRows])
  const schemaFields = useMemo(() => {
    const merged = new Map<string, GenerateSelectedOptionField>()
    const ownsAudioFields = isOpenAIAudioEngine(engineId)
    // Fresh rows win. Stale rows retain only field identity/type for explicit-value editing,
    // never route defaults, catalogs, constraints, descriptions, or resolved values.
    const prioritizedRows = [...confirmedRows, ...relevantRows]
    prioritizedRows.forEach((row) => {
      const confirmed = confirmedRows.includes(row)
      Object.entries(row.selected_options?.fields || {}).forEach(([name, field]) => {
        if (ownsAudioFields && OPENAI_AUDIO_OWNED_FIELDS.has(name)) return
        if (!merged.has(name)) merged.set(name, confirmed ? field : { type: field.type, title: field.title })
      })
    })
    return merged
  }, [confirmedRows, engineId, relevantRows])
  const explicitOptions = engineOptions[engineId] || {}
  const baselineOptions = baselineEngineOptions[engineId] || {}
  const oauthImage = engineId === OPENAI_IMAGE_ENGINE_ID && slot === 'IMAGE'
    && isOpenAIImageOAuthMode(explicitOptions.auth_mode as GenerateOpenAIAuthMode | null)
  const commonFieldNames = COMMON_FIELD_ORDER.filter((name) => schemaFields.has(name) || (oauthImage && name === 'model'))
  const unknownAdvancedEntries = Object.entries(explicitOptions).filter(([name]) => (
    !schemaFields.has(name)
    && !OWNED_TECHNICAL_KEYS.has(name)
    && !(oauthImage && name === 'model')
    && !(isOpenAIAudioEngine(engineId) && OPENAI_AUDIO_OWNED_FIELDS.has(name))
  ))
  const authChanged = engineId === OPENAI_IMAGE_ENGINE_ID && !valuesEqual(explicitOptions.auth_mode, baselineOptions.auth_mode)
  const modelRows = confirmedRows.filter((row) => row.effective_configuration?.model != null)

  if (PROVIDER_EXTENSION_ENGINES.has(engineId)) return null
  if (!oauthImage && schemaFields.size === 0 && modelRows.length === 0 && unknownAdvancedEntries.length === 0) return null

  const renderField = (name: string, field: GenerateSelectedOptionField) => {
    const inputId = `generate-common-${engineId}-${slot.toLowerCase()}-${name}`
    const explicit = Object.prototype.hasOwnProperty.call(explicitOptions, name)
    const explicitValue = explicitOptions[name]
    const savedExplicit = Object.prototype.hasOwnProperty.call(baselineOptions, name)
    const savedValue = baselineOptions[name]
    const isDirtyValue = authChanged || explicit !== savedExplicit || (explicit && !valuesEqual(explicitValue, savedValue))
    const effectiveRow = confirmedRows.find((row) => Object.prototype.hasOwnProperty.call(row.effective_configuration?.options || {}, name))
      || (name === 'model' ? modelRows[0] : undefined)
    const hasEffectiveValue = name === 'model'
      ? effectiveRow?.effective_configuration?.model != null
      : Boolean(effectiveRow && Object.prototype.hasOwnProperty.call(effectiveRow.effective_configuration?.options || {}, name))
    const effectiveValue = name === 'model'
      ? effectiveRow?.effective_configuration?.options[name] ?? effectiveRow?.effective_configuration?.model
      : effectiveRow?.effective_configuration?.options[name]
    const schemaDefault = fieldDefault(field)
    const automaticLabel = hasEffectiveValue
      ? t('generateConnector.commonSettings.automatic', { value: formatValue(effectiveValue) })
      : schemaDefault != null
        ? t('generateConnector.commonSettings.schemaHint', { value: formatValue(schemaDefault) })
        : t('generateConnector.commonSettings.automaticUnresolved')
    const source = explicit
      ? effectiveRow?.effective_configuration?.option_sources[name] || 'binding_set'
      : name === 'model'
        ? effectiveRow?.effective_configuration?.option_sources[name] || effectiveRow?.effective_configuration?.model_source || null
        : effectiveRow?.effective_configuration?.option_sources[name] || null
    const label = COMMON_FIELD_LABEL_KEYS[name] ? t(COMMON_FIELD_LABEL_KEYS[name]) : field.title || formatFieldName(name)
    const type = resolveFieldType(field)
    const enumValues = field.enum || []
    // Advisory choices never become a closed validation enum; saved and future IDs remain editable.
    const modelChoices = name === 'model' && enumValues.length === 0 ? field.suggested_values || [] : []
    const matchedModelIndex = explicit ? modelChoices.findIndex((item) => item.value === explicitValue) : -1
    const customModel = customModelEditor === inputId || (explicit && matchedModelIndex < 0)
    const defaultModelLabel = modelChoices.find((item) => item.value === schemaDefault)?.label ?? formatValue(schemaDefault)
    const matchedEnumIndex = explicit ? enumValues.findIndex((item) => valuesEqual(item, explicitValue)) : -1
    const preservedEnumValue = explicit && enumValues.length > 0 && matchedEnumIndex < 0
    const value = explicit ? explicitValue : ''
    const resetLabel = t('generateConnector.commonSettings.resetField', { field: label })
    const sourceLabel = resolveSourceLabel(source, t)

    return (
      <div className={`generate-common-field${modelChoices.length > 0 ? ' generate-common-field--model' : ''}`} key={name} data-testid={`generate-common-field-${engineId}-${name}`}>
        <div className="generate-common-field-heading">
          <label htmlFor={inputId}>{label}</label>
          <div className="generate-common-field-actions">
            {field.description && (
              <span className="generate-common-field-help" title={field.description} aria-label={field.description}>
                <Info size={11} aria-hidden="true" />
              </span>
            )}
          {explicit && (
            <button type="button" onClick={() => { if (name === 'model') setCustomModelEditor(null); onOptionChange(engineId, name, undefined) }} aria-label={resetLabel} title={resetLabel}>
              <RotateCcw size={11} aria-hidden="true" />
              <span>{t('generateConnector.commonSettings.reset')}</span>
            </button>
          )}
          </div>
        </div>
        {modelChoices.length > 0 ? (
          <>
            <select
              id={inputId}
              className="settings-input w-full"
              title={customModel ? formatValue(explicitValue ?? '') : modelChoices[matchedModelIndex]?.label ?? defaultModelLabel}
              value={customModel ? 'custom' : matchedModelIndex >= 0 ? `suggested:${matchedModelIndex}` : ''}
              aria-describedby={`${inputId}-notice`}
              onChange={(event) => {
                if (event.target.value === 'custom') {
                  // Opening the editor is not a configuration mutation.
                  setCustomModelEditor(inputId)
                  return
                }
                setCustomModelEditor(null)
                if (!event.target.value) {
                  onOptionChange(engineId, name, undefined)
                  return
                }
                const index = Number(event.target.value.slice('suggested:'.length))
                if (Number.isInteger(index) && modelChoices[index]) onOptionChange(engineId, name, modelChoices[index].value)
              }}
            >
              <option value="">{schemaDefault != null ? t('generateConnector.commonSettings.modelUseDefault', { label: defaultModelLabel }) : automaticLabel}</option>
              {modelChoices.map((choice, index) => (
                <option key={choice.value} value={`suggested:${index}`}>
                  {choice.value === schemaDefault ? t('generateConnector.commonSettings.modelDefault', { label: choice.label }) : choice.label}
                </option>
              ))}
              <option value="custom">{t('generateConnector.commonSettings.modelCustom')}</option>
            </select>
            {customModel && (
              <input
                className="settings-input w-full font-mono"
                type="text"
                aria-label={t('generateConnector.commonSettings.modelCustomLabel')}
                value={explicit ? formatValue(explicitValue) : ''}
                placeholder={schemaDefault != null ? formatValue(schemaDefault) : ''}
                onChange={(event) => onOptionChange(engineId, name, event.target.value || undefined)}
              />
            )}
            <p id={`${inputId}-notice`} className="generate-common-field-meta">{t('generateConnector.commonSettings.modelCatalogNotice')}</p>
          </>
        ) : enumValues.length > 0 ? (
          <select
            id={inputId}
            className="settings-input w-full"
            value={preservedEnumValue ? 'preserved' : matchedEnumIndex >= 0 ? enumToken(matchedEnumIndex) : ''}
            onChange={(event) => {
              if (!event.target.value) {
                onOptionChange(engineId, name, undefined)
                return
              }
              if (event.target.value === 'preserved') return
              const index = Number(event.target.value.slice('enum:'.length))
              if (Number.isInteger(index) && index >= 0 && index < enumValues.length) {
                onOptionChange(engineId, name, enumValues[index])
              }
            }}
          >
            <option value="">{automaticLabel}</option>
            {preservedEnumValue && (
              <option value="preserved">{t('generateConnector.commonSettings.preservedEnumValue', { value: formatValue(explicitValue) })}</option>
            )}
            {enumValues.map((item, index) => <option key={`${enumToken(index)}:${formatValue(item)}`} value={enumToken(index)}>{formatValue(item)}</option>)}
          </select>
        ) : type === 'object' || type === 'array' ? (
          <pre id={inputId} className="generate-common-readonly-value" aria-label={label} aria-readonly="true">
            {explicit
              ? formatValue(explicitValue)
              : hasEffectiveValue
                ? formatValue(effectiveValue)
                : schemaDefault != null
                  ? formatValue(schemaDefault)
                  : t('generateConnector.commonSettings.noStructuredValue')}
          </pre>
        ) : type === 'integer' || type === 'number' ? (
          <input
            id={inputId}
            className="settings-input w-full"
            type="number"
            step={type === 'integer' ? 1 : 'any'}
            min={field.minimum ?? field.min}
            max={field.maximum ?? field.max}
            value={typeof value === 'number' || typeof value === 'string' ? value : ''}
            placeholder={effectiveValue != null ? formatValue(effectiveValue) : schemaDefault != null ? formatValue(schemaDefault) : t('generateConnector.commonSettings.automaticUnresolved')}
            onChange={(event) => onOptionChange(engineId, name, event.target.value === '' ? undefined : Number(event.target.value))}
          />
        ) : type === 'boolean' ? (
          <select
            id={inputId}
            className="settings-input w-full"
            value={typeof value === 'boolean' ? String(value) : ''}
            onChange={(event) => onOptionChange(engineId, name, event.target.value === '' ? undefined : event.target.value === 'true')}
          >
            <option value="">{automaticLabel}</option>
            <option value="true">{t('generateConnector.commonSettings.enabled')}</option>
            <option value="false">{t('generateConnector.commonSettings.disabled')}</option>
          </select>
        ) : (
          <input
            id={inputId}
            className="settings-input w-full font-mono"
            type="text"
            value={typeof value === 'string' ? value : ''}
            placeholder={effectiveValue != null ? formatValue(effectiveValue) : schemaDefault != null ? formatValue(schemaDefault) : t('generateConnector.commonSettings.automaticUnresolved')}
            onChange={(event) => onOptionChange(engineId, name, event.target.value || undefined)}
          />
        )}
        <div className="generate-common-field-meta">
          <span>{explicit
            ? isDirtyValue
              ? t('generateConnector.commonSettings.draftValue')
              : hasEffectiveValue && valuesEqual(explicitValue, effectiveValue)
                ? t('generateConnector.commonSettings.backendEffective')
                : t('generateConnector.commonSettings.savedRuntimeUnconfirmed')
            : hasEffectiveValue
              ? t('generateConnector.commonSettings.backendEffective')
              : schemaDefault != null
                ? t('generateConnector.commonSettings.schemaHintLabel')
                : t('generateConnector.commonSettings.automaticUnresolved')}</span>
          {hasEffectiveValue && effectiveValue != null && <code>{formatValue(effectiveValue)}</code>}
          {!hasEffectiveValue && schemaDefault != null && <code>{formatValue(schemaDefault)}</code>}
          {hasEffectiveValue && sourceLabel && <span>{t('generateConnector.commonSettings.source', { source: sourceLabel })}</span>}
        </div>
      </div>
    )
  }

  return (
    <section className="generate-common-settings" aria-label={t('generateConnector.commonSettings.title')}>
      <div className="generate-common-settings-heading">
        <div>
          <span>{t('generateConnector.commonSettings.connection')}</span>
          <strong>{engineLabel}</strong>
        </div>
        <SlidersHorizontal size={15} aria-hidden="true" />
      </div>

      <div className={oauthImage ? 'generate-common-settings-heading' : 'generate-common-models'} aria-label={t(oauthImage ? 'generateConnector.openAIAuth.standardImage' : 'generateConnector.commonSettings.actualModels')}>
        {oauthImage ? (
          <div data-testid="generate-oauth-image-standard">
            <strong>{t('generateConnector.openAIAuth.standardImage')}</strong>
          </div>
        ) : modelRows.length > 0 ? Array.from(new Map(modelRows.map((row) => {
          const model = formatValue(row.effective_configuration?.model)
          const provider = toNonEmptyString(row.effective_configuration?.provider) || ''
          const source = toNonEmptyString(row.effective_configuration?.model_source) || ''
          const key = `${model}:${provider}:${source}`
          return [key, { model, provider, source, transforms: modelRows.filter((candidate) => (
            formatValue(candidate.effective_configuration?.model) === model
            && (toNonEmptyString(candidate.effective_configuration?.provider) || '') === provider
            && (toNonEmptyString(candidate.effective_configuration?.model_source) || '') === source
          )).map((candidate) => candidate.transform.replace('->', ' → ')) }]
        })).values()).map((item) => (
          <div key={`${item.model}:${item.provider}:${item.source}`}>
            <span>{item.transforms.join(' · ')}</span>
            <strong data-testid={`generate-actual-model-${engineId}`}>{item.model}</strong>
            {item.provider && <small>{item.provider}</small>}
            {item.source && <small>{resolveSourceLabel(item.source, t)}</small>}
          </div>
        )) : (
          <div className="generate-common-models-unverified">
            <CircleDashed size={13} aria-hidden="true" />
            <span>{t('generateConnector.commonSettings.modelUnverified')}</span>
          </div>
        )}
      </div>

      {oauthImage && (
        <>
          <p className="generate-ops-option-help">{t('generateConnector.openAIAuth.standardImageSave')}</p>
          <p className="generate-ops-option-help">{t('generateConnector.openAIAuth.outputUnobserved')}</p>
          <p className="generate-common-field-meta" data-testid="generate-oauth-requested-size">
            {t('generateConnector.openAIAuth.requestedSize')}: <code>{formatValue(explicitOptions.size ?? confirmedRows[0]?.effective_configuration?.options.size ?? schemaFields.get('size')?.default ?? t('generateConnector.commonSettings.automaticUnresolved'))}</code>
          </p>
        </>
      )}

      <details className="generate-common-diagnostics">
        <summary>{t('generateConnector.commonSettings.diagnostics')}</summary>
        <dl>
          <div><dt>{t('generateConnector.commonSettings.engineId')}</dt><dd>{engineId}</dd></div>
          {confirmedRows.map((row) => (
            <div key={`${row.transform}-${row.resolved_route?.route_id || row.transform}`}>
              <dt>{row.transform.replace('->', ' → ')}</dt>
              <dd>{row.resolved_route?.route_id || row.resolved_route?.target_ref || '—'}</dd>
            </div>
          ))}
        </dl>
        {engineId === 'openai_gpt_image_2' && <p className="generate-ops-option-hint">{t('generateConnector.commonSettings.engineIdHelp')}</p>}
      </details>

      {commonFieldNames.length > 0 && (
        <div className="generate-common-routine">
          <h5>{t('generateConnector.commonSettings.routine')}</h5>
          <div className="generate-common-field-grid">
            {commonFieldNames.map((name) => renderField(name, schemaFields.get(name) ?? { type: 'string' }))}
          </div>
        </div>
      )}

      {(Array.from(schemaFields.keys()).some((name) => !COMMON_FIELD_ORDER.includes(name as typeof COMMON_FIELD_ORDER[number])) || unknownAdvancedEntries.length > 0) && (
        <details className="generate-common-advanced">
          <summary>{t('generateConnector.commonSettings.advanced')}</summary>
          <div className="generate-common-field-grid">
            {Array.from(schemaFields.entries())
              .filter(([name]) => !COMMON_FIELD_ORDER.includes(name as typeof COMMON_FIELD_ORDER[number]) && !OWNED_TECHNICAL_KEYS.has(name))
              .map(([name, field]) => renderField(name, field))}
          </div>
          {unknownAdvancedEntries.length > 0 && (
            <div className="generate-common-preserved" data-testid={`generate-preserved-options-${engineId}`}>
              <strong>{t('generateConnector.commonSettings.preservedTitle')}</strong>
              <p>{t('generateConnector.commonSettings.preservedHelp')}</p>
              <dl>
                {unknownAdvancedEntries.map(([name, value]) => (
                  <div key={name}><dt>{name}</dt><dd>{formatValue(value)}</dd></div>
                ))}
              </dl>
            </div>
          )}
        </details>
      )}
    </section>
  )
}

export default GenerateProviderSettings
