import clsx from 'clsx'
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  LockKeyhole,
  RefreshCw,
  RotateCcw,
  Save,
  SlidersHorizontal,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import apiClient from '../../api/client'
import type {
  ConnectorProfileEffectiveDomainView,
  ConnectorProfileEffectivePreview,
  ConnectorProfileScopeType,
  ConnectorUseSiteOverride,
} from '../../api/connectorProfiles.contract'
import type { ConnectorProfileUseSiteContext } from '../../stores/uiStore'
import ConnectorProfileFieldControl from './shared/ConnectorProfileFieldControl'
import {
  getConnectorProfileAuthoringSpec,
  resolveConnectorIdForProfileAuthoring,
  type ConnectorProfileFieldDescriptor,
  type ConnectorProfileFieldOption,
  type ConnectorProfileFieldOptionSource,
} from './shared/connectorProfileAuthoringContract'
import {
  cloneSparseConfigs,
  getSparsePath,
  hasSparsePath,
  isEmptySparseConfigs,
  isSparseConfigs,
  pruneSparseConfigs,
  setSparsePath,
  sparseConfigsEqual,
  unsetSparsePath,
  type ConnectorProfileSparseRecord,
} from './shared/connectorProfileSparse'

interface ConnectorProfileUseSiteSettingsProps {
  connector: Record<string, any> | null | undefined
  context: ConnectorProfileUseSiteContext
  preferredScopeKey?: string | null
  reloadToken?: number
}

interface ScopeDefinition {
  type: ConnectorProfileScopeType
  key: string
  label: string
  description: string
}

interface DynamicOptionState {
  options: ConnectorProfileFieldOption[]
  loading: boolean
  error: string | null
}

function errorMessage(error: unknown): string {
  const candidate = error as {
    response?: { data?: { detail?: unknown } }
    message?: string
  }
  const detail = candidate.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail.map((item) => {
      if (item && typeof item === 'object' && 'msg' in item) return String(item.msg)
      return String(item)
    }).join(', ')
  }
  if (detail && typeof detail === 'object') {
    if ('message' in detail) return String(detail.message)
    if ('msg' in detail) return String(detail.msg)
    return JSON.stringify(detail)
  }
  return candidate.message || 'Connector Profile use-site operation failed.'
}

function bindingSetOptionsFromResponse(
  response: unknown,
  source: ConnectorProfileFieldOptionSource,
): ConnectorProfileFieldOption[] {
  if (!isRecord(response) || response.success === false || !isRecord(response.output)) {
    throw new Error(`Unable to load ${source === 'generate_binding_sets' ? 'Generate' : 'World'} binding sets.`)
  }
  const payload = response.output
  if (payload.success === false || payload.ok === false || !isRecord(payload.data) || !Array.isArray(payload.data.binding_sets)) {
    throw new Error(`Unable to load ${source === 'generate_binding_sets' ? 'Generate' : 'World'} binding sets.`)
  }

  const seen = new Set<string>()
  const rows: Array<ConnectorProfileFieldOption & { isDefault: boolean }> = []
  for (const candidate of payload.data.binding_sets) {
    if (!isRecord(candidate) || typeof candidate.name !== 'string' || !candidate.name.trim()) continue
    const value = candidate.name.trim()
    if (seen.has(value)) continue
    seen.add(value)
    const displayName = typeof candidate.display_name === 'string' ? candidate.display_name.trim() : ''
    rows.push({
      value,
      label: displayName && displayName !== value ? `${displayName} (${value})` : value,
      isDefault: candidate.is_default === true,
    })
  }
  rows.sort((left, right) => Number(right.isDefault) - Number(left.isDefault) || left.label.localeCompare(right.label))
  return rows.map(({ value, label }) => ({ value, label }))
}

async function loadBindingSetOptions(source: ConnectorProfileFieldOptionSource): Promise<ConnectorProfileFieldOption[]> {
  const toolName = source === 'generate_binding_sets' ? 'generate' : 'world'
  const response = await apiClient.executeUtcpTool(toolName, { action: 'list_binding_sets' })
  return bindingSetOptionsFromResponse(response, source)
}

function provenanceLabel(source: string | undefined, defaultSource: string | undefined): string {
  if (!source) return defaultSource === 'user_or_deployment_default' ? 'Default' : 'Inherited'
  if (source.startsWith('profile_revision:')) return 'Profile'
  if (source.startsWith('processor_override:')) return 'Processor'
  if (source.startsWith('node_override:')) return 'Node'
  if (source === 'request' || source.startsWith('request:')) return 'Request'
  return 'Inherited'
}

function displayValue(value: unknown): string {
  if (value === undefined) return 'Not resolved'
  if (value === null) return 'null'
  if (typeof value === 'string') return value || 'Empty string'
  return JSON.stringify(value)
}


interface ExplicitUseSiteContext {
  aiInstanceId: string
  processorId: string
  nodeId: string | null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function nullableIdentity(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function buildUseSiteAuthorityKey(
  context: ExplicitUseSiteContext | null,
  connectorId: string,
): string | null {
  if (!context || !connectorId) return null
  return JSON.stringify([
    context.aiInstanceId,
    context.processorId,
    context.nodeId,
    connectorId,
  ])
}

function validateOverrideRows(
  response: unknown,
  context: ExplicitUseSiteContext,
  connectorId: string,
  scopes: readonly ScopeDefinition[],
): ConnectorUseSiteOverride[] {
  if (!isRecord(response) || !Array.isArray(response.overrides)) {
    throw new Error('Connector Profile override response is malformed.')
  }

  const seen = new Set<string>()
  const allowedScopeKeys = new Set(scopes.map((scope) => `${scope.type}:${scope.key}`))
  const relevant: ConnectorUseSiteOverride[] = []

  for (const candidate of response.overrides) {
    if (
      !isRecord(candidate)
      || typeof candidate.override_id !== 'string'
      || !candidate.override_id.trim()
      || candidate.ai_instance_id !== context.aiInstanceId
      || candidate.processor_id !== context.processorId
      || typeof candidate.connector_id !== 'string'
      || !candidate.connector_id.trim()
      || (candidate.scope_type !== 'processor' && candidate.scope_type !== 'node')
      || typeof candidate.scope_key !== 'string'
      || (candidate.scope_type === 'processor' && candidate.scope_key !== 'processor')
      || (candidate.scope_type === 'node' && !candidate.scope_key.startsWith('node:'))
      || !isSparseConfigs(candidate.configs)
      || typeof candidate.content_hash !== 'string'
    ) {
      throw new Error('Connector Profile override response does not match the requested AI × Processor authority.')
    }

    const rowIdentity = `${candidate.connector_id}:${candidate.scope_type}:${candidate.scope_key}`
    if (seen.has(rowIdentity)) {
      throw new Error('Connector Profile override response contains ambiguous duplicate rows.')
    }
    seen.add(rowIdentity)

    if (
      candidate.connector_id === connectorId
      && allowedScopeKeys.has(`${candidate.scope_type}:${candidate.scope_key}`)
    ) {
      relevant.push(candidate as unknown as ConnectorUseSiteOverride)
    }
  }

  return relevant
}

function isRestrictionReceipt(value: unknown): boolean {
  return isRecord(value)
    && typeof value.attempted_source === 'string'
    && typeof value.restrictive_source === 'string'
    && 'attempted_value' in value
    && 'effective_value' in value
    && typeof value.strategy === 'string'
}

function validateEffectivePreview(
  response: unknown,
  context: ExplicitUseSiteContext,
  connectorId: string,
  authoringSpec: ReturnType<typeof getConnectorProfileAuthoringSpec>,
): ConnectorProfileEffectivePreview {
  if (
    !authoringSpec
    || !isRecord(response)
    || response.schema_version !== 2
    || response.resolver !== 'connector_profile_v2'
    || typeof response.content_hash !== 'string'
    || response.ai_instance_id !== context.aiInstanceId
    || nullableIdentity(response.processor_id) !== context.processorId
    || nullableIdentity(response.node_id) !== context.nodeId
    || !isRecord(response.configs)
    || !isRecord(response.configs[connectorId])
    || !Array.isArray(response.connection_bindings)
  ) {
    throw new Error('Connector Profile preview does not match the requested AI × Processor × node authority.')
  }

  const connectorViews = response.configs[connectorId] as Record<string, unknown>
  for (const domain of authoringSpec.domains) {
    const view = connectorViews[domain.domain]
    if (
      !isRecord(view)
      || !isRecord(view.config)
      || !isRecord(view.provenance)
      || !isRecord(view.restrictions)
      || !Object.values(view.restrictions).every(isRestrictionReceipt)
      || typeof view.default_source !== 'string'
      || !Array.isArray(view.layers)
    ) {
      throw new Error(`Connector Profile preview domain ${domain.domain} is malformed.`)
    }
  }

  return response as unknown as ConnectorProfileEffectivePreview
}

function FieldEditor({
  scope,
  domain,
  descriptor,
  draft,
  effectiveView,
  disabled,
  onSet,
  onInherit,
  dynamicOptionState,
}: {
  scope: ScopeDefinition
  domain: string
  descriptor: ConnectorProfileFieldDescriptor
  draft: ConnectorProfileSparseRecord
  effectiveView: ConnectorProfileEffectiveDomainView | undefined
  disabled: boolean
  onSet: (path: readonly string[], value: unknown) => void
  onInherit: (path: readonly string[]) => void
  dynamicOptionState?: DynamicOptionState
}) {
  const domainPath = [domain, ...descriptor.path]
  const authored = hasSparsePath(draft, domainPath)
  const authoredValue = getSparsePath(draft, domainPath)
  const effectiveValue = getSparsePath(effectiveView?.config, descriptor.path)
  const renderedValue = authored ? authoredValue : effectiveValue ?? descriptor.fallbackValue
  const fieldPath = descriptor.path.join('.')
  const source = effectiveView?.provenance[fieldPath]
  const restriction = effectiveView?.restrictions[fieldPath]
  const sourceLabel = provenanceLabel(source, effectiveView?.default_source)

  const renderedString = typeof renderedValue === 'string' ? renderedValue : ''
  const dynamicOptions = descriptor.optionSource
    ? [
        { value: '', label: 'No use-site preference' },
        ...(dynamicOptionState?.options || []),
      ]
    : descriptor.options
  const dynamicValueAbsent = Boolean(
    descriptor.optionSource
    && renderedString
    && !dynamicOptions?.some((option) => option.value === renderedString),
  )
  const dynamicValueMissing = Boolean(
    dynamicValueAbsent
    && dynamicOptionState?.loading === false
    && dynamicOptionState.error === null,
  )
  const controlDescriptor = descriptor.optionSource
    ? {
        ...descriptor,
        options: dynamicValueAbsent
          ? [
              ...(dynamicOptions || []),
              {
                value: renderedString,
                label: dynamicValueMissing
                  ? `Missing shared asset: ${renderedString}`
                  : `Current saved value: ${renderedString}`,
              },
            ]
          : dynamicOptions,
      }
    : descriptor

  return (
    <div className={clsx('settings-row', descriptor.kind === 'stringList' && !descriptor.options?.length && 'settings-row--stacked')}>
      <div className="settings-row-content min-w-0">
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="settings-row-title">{descriptor.label}</div>
          <span
            className={clsx(
              'rounded-full border px-1.5 py-0.5 text-[8px] font-semibold uppercase tracking-wide',
              authored
                ? 'border-sky-400/30 bg-sky-400/10 text-sky-200'
                : 'border-ide-border/60 bg-ide-panel text-ide-muted',
            )}
            title={authored ? `${scope.label} authors this leaf.` : 'This leaf is inherited at the current scope.'}
          >
            {authored ? scope.label : 'Inherited'}
          </span>
          <span
            className="rounded-full border border-ide-border/60 bg-ide-bg/50 px-1.5 py-0.5 text-[8px] font-semibold uppercase tracking-wide text-ide-muted"
            title={source || effectiveView?.default_source || 'Effective source unavailable'}
          >
            Effective: {sourceLabel}
          </span>
          {restriction ? (
            <span
              className="inline-flex items-center gap-1 rounded-full border border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] px-1.5 py-0.5 text-[8px] font-semibold uppercase tracking-wide text-[var(--status-warning-text)]"
              title={`Attempted at ${restriction.attempted_source}; clamped by ${restriction.restrictive_source} (${restriction.strategy}).`}
            >
              <SlidersHorizontal size={8} /> Restricted / clamped
            </span>
          ) : null}
        </div>
        <div className="settings-row-subtitle">{descriptor.description}</div>
        {descriptor.optionSource && dynamicOptionState?.loading ? (
          <div className="mt-1 text-[10px] text-ide-muted">Loading user-owned binding assets…</div>
        ) : null}
        {descriptor.optionSource && dynamicOptionState?.error ? (
          <div className="mt-1 text-[10px] text-[var(--status-warning-text)]">
            Binding assets could not be refreshed. Other policy fields remain editable; retry with the Settings reload button.
          </div>
        ) : null}
        {dynamicValueMissing ? (
          <div className="mt-1 text-[10px] text-[var(--status-danger-text)]">
            The saved preferred binding asset no longer exists. Runtime fails closed until this leaf is changed or inherited.
          </div>
        ) : null}
        <div className="mt-1 truncate font-mono text-[10px] text-ide-muted" title={`${domain}.${fieldPath}`}>
          {domain}.{fieldPath} · saved effective: {displayValue(effectiveValue)}
        </div>
      </div>
      <div className={clsx('flex min-w-[180px] items-center justify-end gap-2', descriptor.kind === 'stringList' && !descriptor.options?.length && 'mt-2 w-full')}>
        <ConnectorProfileFieldControl
          descriptor={controlDescriptor}
          value={renderedValue}
          disabled={disabled || Boolean(descriptor.optionSource && dynamicOptionState?.loading)}
          onChange={(value) => onSet(domainPath, value)}
        />
        {authored ? (
          <button
            type="button"
            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-ide-border/60 px-2 py-1 text-[9px] text-ide-muted hover:text-ide-text"
            title="Remove only this authored leaf and restore inheritance."
            disabled={disabled}
            onClick={() => onInherit(domainPath)}
          >
            <RotateCcw size={10} /> Inherit
          </button>
        ) : null}
      </div>
    </div>
  )
}

export default function ConnectorProfileUseSiteSettings({
  connector,
  context,
  preferredScopeKey = null,
  reloadToken = 0,
}: ConnectorProfileUseSiteSettingsProps) {
  const connectorId = useMemo(() => resolveConnectorIdForProfileAuthoring(connector), [connector])
  const authoringSpec = useMemo(() => getConnectorProfileAuthoringSpec(connectorId), [connectorId])
  const explicitContext = useMemo(() => {
    const aiInstanceId = context.aiInstanceId.trim()
    const processorId = context.processorId.trim()
    const nodeId = context.nodeId?.trim() || null
    return aiInstanceId && processorId ? { aiInstanceId, processorId, nodeId } : null
  }, [context.aiInstanceId, context.nodeId, context.processorId])
  const scopes = useMemo<ScopeDefinition[]>(() => {
    if (!explicitContext) return []
    const values: ScopeDefinition[] = [{
      type: 'processor',
      key: 'processor',
      label: 'Processor',
      description: 'Only when this AI uses this shared Processor.',
    }]
    if (explicitContext.nodeId) {
      values.push({
        type: 'node',
        key: `node:${explicitContext.nodeId}`,
        label: 'Node',
        description: 'Only at this exact graph node, after the Processor change.',
      })
    }
    return values
  }, [explicitContext])
  const [activeScopeKey, setActiveScopeKey] = useState(() => preferredScopeKey || 'processor')
  const [overrides, setOverrides] = useState<ConnectorUseSiteOverride[]>([])
  const [draft, setDraft] = useState<ConnectorProfileSparseRecord>({})
  const [preview, setPreview] = useState<ConnectorProfileEffectivePreview | null>(null)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)

  const [dynamicOptionStates, setDynamicOptionStates] = useState<Partial<Record<ConnectorProfileFieldOptionSource, DynamicOptionState>>>({})

  const [loadedAuthorityKey, setLoadedAuthorityKey] = useState<string | null>(null)
  const [draftMutationKey, setDraftMutationKey] = useState<string | null>(null)
  const authorityKey = useMemo(
    () => buildUseSiteAuthorityKey(explicitContext, connectorId),
    [connectorId, explicitContext],
  )
  const authorityKeyRef = useRef<string | null>(authorityKey)
  const requestGenerationRef = useRef(0)
  const optionGenerationRef = useRef(0)
  authorityKeyRef.current = authorityKey

  const activeMutationKeyRef = useRef<string | null>(null)

  const activeScope = scopes.find((scope) => scope.key === activeScopeKey) || scopes[0]
  const authorityReady = Boolean(authorityKey && loadedAuthorityKey === authorityKey)
  const activeMutationKey = authorityKey && activeScope
    ? `${authorityKey}:${activeScope.type}:${activeScope.key}`
    : null

  activeMutationKeyRef.current = activeMutationKey
  const draftReady = Boolean(authorityReady && activeMutationKey && draftMutationKey === activeMutationKey)
  const selectedOverride = useMemo(() => {
    if (!authorityReady) return null
    return overrides.find((item) => (
      item.ai_instance_id === explicitContext?.aiInstanceId
      && item.processor_id === explicitContext?.processorId
      && item.connector_id === connectorId
      && item.scope_type === activeScope?.type
      && item.scope_key === activeScope?.key
    )) || null
  }, [activeScope?.key, activeScope?.type, authorityReady, connectorId, explicitContext?.aiInstanceId, explicitContext?.processorId, overrides])
  const persistedConfigs = useMemo(
    () => cloneSparseConfigs(selectedOverride?.configs || {}),
    [selectedOverride?.configs],
  )
  const visibleDraft = draftReady ? draft : {}
  const visiblePreview = authorityReady ? preview : null
  const dirty = draftReady && !sparseConfigsEqual(draft, persistedConfigs)

  const dynamicOptionSources = useMemo(() => {
    const sources = new Set<ConnectorProfileFieldOptionSource>()
    authoringSpec?.domains.forEach((domain) => domain.fields.forEach((descriptor) => {
      if (descriptor.optionSource) sources.add(descriptor.optionSource)
    }))
    return Array.from(sources)
  }, [authoringSpec])

  const reloadDynamicOptions = useCallback(async () => {
    const generation = optionGenerationRef.current + 1
    optionGenerationRef.current = generation
    if (!dynamicOptionSources.length) {
      setDynamicOptionStates({})
      return
    }
    setDynamicOptionStates(Object.fromEntries(dynamicOptionSources.map((source) => [source, {
      options: [],
      loading: true,
      error: null,
    }])))
    await Promise.all(dynamicOptionSources.map(async (source) => {
      try {
        const options = await loadBindingSetOptions(source)
        if (optionGenerationRef.current !== generation) return
        setDynamicOptionStates((current) => ({
          ...current,
          [source]: { options, loading: false, error: null },
        }))
      } catch (caught) {
        if (optionGenerationRef.current !== generation) return
        setDynamicOptionStates((current) => ({
          ...current,
          [source]: { options: [], loading: false, error: errorMessage(caught) },
        }))
      }
    }))
  }, [dynamicOptionSources])

  const reload = useCallback(async ({ preserveSuccess = false }: { preserveSuccess?: boolean } = {}) => {
    if (!explicitContext || !connectorId || !authoringSpec || !authorityKey) return
    const requestedAuthorityKey = authorityKey
    const requestGeneration = requestGenerationRef.current + 1
    requestGenerationRef.current = requestGeneration
    setLoading(true)

    setSaving(false)
    setLoadedAuthorityKey(null)
    setDraftMutationKey(null)
    setOverrides([])
    setPreview(null)
    setDraft({})
    setError(null)
    if (!preserveSuccess) setSuccess(null)
    try {
      const [overrideResponse, previewResponse] = await Promise.all([
        apiClient.listAIConnectorUseSiteOverrides(explicitContext.aiInstanceId, explicitContext.processorId),
        apiClient.previewEffectiveConnectorProfile({
          ai_instance_id: explicitContext.aiInstanceId,
          processor_id: explicitContext.processorId,
          node_id: explicitContext.nodeId,
          connector_ids: [connectorId],
        }),
      ])
      if (
        requestGenerationRef.current !== requestGeneration
        || authorityKeyRef.current !== requestedAuthorityKey
      ) return
      const nextOverrides = validateOverrideRows(overrideResponse, explicitContext, connectorId, scopes)
      const nextPreview = validateEffectivePreview(previewResponse, explicitContext, connectorId, authoringSpec)
      setOverrides(nextOverrides)
      setPreview(nextPreview)
      setLoadedAuthorityKey(requestedAuthorityKey)
    } catch (caught) {
      if (
        requestGenerationRef.current !== requestGeneration
        || authorityKeyRef.current !== requestedAuthorityKey
      ) return
      setLoadedAuthorityKey(null)
      setDraftMutationKey(null)
      setOverrides([])
      setPreview(null)
      setDraft({})
      setError(errorMessage(caught))
    } finally {
      if (
        requestGenerationRef.current === requestGeneration
        && authorityKeyRef.current === requestedAuthorityKey
      ) setLoading(false)
    }
  }, [authoringSpec, authorityKey, connectorId, explicitContext, scopes])

  useEffect(() => {
    if (!authorityKey || !explicitContext || !authoringSpec) {
      requestGenerationRef.current += 1
      setLoading(false)
      setSaving(false)
      setLoadedAuthorityKey(null)
      setDraftMutationKey(null)
      setOverrides([])
      setPreview(null)
      setDraft({})
      setError(null)
      setSuccess(null)
      optionGenerationRef.current += 1
      setDynamicOptionStates({})
      return
    }
    void reload()
    void reloadDynamicOptions()
  }, [authorityKey, authoringSpec, explicitContext, reload, reloadDynamicOptions, reloadToken])

  useEffect(() => {
    if (!authorityReady || !activeMutationKey) {
      setDraft({})
      setDraftMutationKey(null)
      return
    }
    setDraft(cloneSparseConfigs(persistedConfigs))
    setDraftMutationKey(activeMutationKey)
    setError(null)
  }, [activeMutationKey, authorityReady, persistedConfigs, selectedOverride?.content_hash])

  useEffect(() => {
    if (preferredScopeKey && scopes.some((scope) => scope.key === preferredScopeKey)) {
      setActiveScopeKey(preferredScopeKey)
      return
    }
    if (!scopes.some((scope) => scope.key === activeScopeKey)) setActiveScopeKey(scopes[0]?.key || 'processor')
  }, [activeScopeKey, preferredScopeKey, scopes])

  const handleSave = async () => {
    if (
      !explicitContext
      || !activeScope
      || !authoringSpec
      || !authorityKey
      || !authorityReady
      || !draftReady
      || !activeMutationKey
    ) return
    const mutationAuthorityKey = authorityKey
    const mutationKey = activeMutationKey
    setSaving(true)
    setError(null)
    setSuccess(null)
    try {
      const configs = pruneSparseConfigs(draft)
      if (!isSparseConfigs(configs)) {
        throw new Error('Connector Profile override configs must map each domain to a sparse object.')
      }
      if (isEmptySparseConfigs(configs)) {
        if (selectedOverride) {
          await apiClient.removeAIConnectorUseSiteOverride(explicitContext.aiInstanceId, selectedOverride.override_id)
        }
      } else {
        await apiClient.upsertAIConnectorUseSiteOverride(explicitContext.aiInstanceId, {
          processor_id: explicitContext.processorId,
          scope_type: activeScope.type,
          scope_key: activeScope.key,
          connector_id: connectorId,
          configs,
        })
      }
      if (
        authorityKeyRef.current !== mutationAuthorityKey
        || activeMutationKeyRef.current !== mutationKey
      ) return
      setSuccess(isEmptySparseConfigs(configs)
        ? selectedOverride
          ? `${activeScope.label} change removed; all fields inherit again.`
          : `No ${activeScope.label.toLowerCase()} change to save.`
        : `${activeScope.label} change saved for ${authoringSpec.title}.`)
      await reload({ preserveSuccess: true })
    } catch (caught) {
      if (authorityKeyRef.current === mutationAuthorityKey) setError(errorMessage(caught))
    } finally {
      if (authorityKeyRef.current === mutationAuthorityKey) setSaving(false)
    }
  }

  if (!explicitContext || !authoringSpec || !activeScope) {
    return (
      <div className="m-2 rounded-xl border border-dashed border-ide-border/60 px-4 py-5 text-xs leading-relaxed text-ide-muted">
        A typed Connector Profile editor is unavailable because the connector or explicit AI × Processor use-site context is invalid.
      </div>
    )
  }

  return (
    <div className="settings-panel" data-connector-profile-use-site-settings={connectorId}>
      <div className="settings-header">
        <div>
          <h3 className="settings-title">{authoringSpec.title}</h3>
          <p className="settings-description">
            Sparse AI × Processor/node changes. Global connector settings, credentials, Connection state, and Processor Config Presets remain separate.
          </p>
        </div>
        <button
          type="button"
          className="settings-icon-btn"
          disabled={loading || saving}
          title="Reload saved override and effective preview"
          onClick={() => {
            void reload()
            void reloadDynamicOptions()
          }}
        >
          <RefreshCw size={15} className={loading ? 'animate-spin' : ''} />
        </button>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label"><SlidersHorizontal size={12} className="inline mr-1.5" />Use-site authority</div>
        <div className="grid gap-2 p-3 sm:grid-cols-3">
          <div className="rounded-lg border border-ide-border/50 bg-ide-panel/50 px-3 py-2">
            <div className="text-[9px] uppercase tracking-wider text-ide-muted">AI</div>
            <div className="mt-1 truncate font-mono text-[10px] text-ide-text">{explicitContext.aiInstanceId}</div>
          </div>
          <div className="rounded-lg border border-ide-border/50 bg-ide-panel/50 px-3 py-2">
            <div className="text-[9px] uppercase tracking-wider text-ide-muted">Processor</div>
            <div className="mt-1 truncate font-mono text-[10px] text-ide-text">{explicitContext.processorId}</div>
          </div>
          <div className="rounded-lg border border-ide-border/50 bg-ide-panel/50 px-3 py-2">
            <div className="text-[9px] uppercase tracking-wider text-ide-muted">Graph node</div>
            <div className="mt-1 truncate font-mono text-[10px] text-ide-text">{explicitContext.nodeId || 'Processor scope only'}</div>
          </div>
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label">Change scope</div>
        <div className="flex flex-wrap gap-2 p-3" role="tablist" aria-label="Connector Profile change scope">
          {scopes.map((scope) => (
            <button
              key={scope.key}
              type="button"
              role="tab"
              aria-selected={activeScope.key === scope.key}
              className={clsx(
                'rounded-xl border px-3 py-2 text-left transition-colors',
                activeScope.key === scope.key
                  ? 'border-ide-accent/60 bg-ide-accent/10 text-ide-text'
                  : 'border-ide-border/60 text-ide-muted hover:text-ide-text',
              )}
              onClick={() => {
                setSuccess(null)
                setActiveScopeKey(scope.key)
              }}
            >
              <span className="block text-xs font-semibold">{scope.label} change</span>
              <span className="mt-0.5 block text-[10px]">{scope.description}</span>
            </button>
          ))}
        </div>
      </div>

      {error ? (
        <div className="mx-3 mb-4 flex items-start gap-2 rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-3 py-2 text-xs text-[var(--status-danger-text)]">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> {error}
        </div>
      ) : null}
      {success ? (
        <div className="mx-3 mb-4 flex items-start gap-2 rounded-lg border border-[var(--status-success-border)] bg-[var(--status-success-surface)] px-3 py-2 text-xs text-[var(--status-success-text)]">
          <CheckCircle2 size={13} className="mt-0.5 shrink-0" /> {success}
        </div>
      ) : null}

      {authoringSpec.domains.map((domainSpec) => {
        const effectiveView = visiblePreview?.configs[connectorId]?.[domainSpec.domain]
        return (
          <div key={domainSpec.domain} className="settings-group mb-4" data-connector-profile-domain={domainSpec.domain}>
            <div className="settings-group-label">{domainSpec.title}</div>
            <p className="px-4 pb-2 text-xs text-ide-muted">{domainSpec.description}</p>
            {domainSpec.globalOwnerNotice ? (
              <div className="mx-3 mb-3 rounded-lg border border-violet-400/30 bg-violet-400/10 px-3 py-2">
                <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-violet-200">
                  <LockKeyhole size={11} /> Shared asset managed globally
                </div>
                <p className="mt-1 text-[10px] leading-relaxed text-ide-muted">{domainSpec.globalOwnerNotice}</p>
              </div>
            ) : null}
            {domainSpec.fields.map((descriptor) => (
              <FieldEditor
                key={descriptor.id}
                scope={activeScope}
                domain={domainSpec.domain}
                descriptor={descriptor}
                draft={visibleDraft}
                effectiveView={effectiveView}
                disabled={!draftReady || saving}
                dynamicOptionState={descriptor.optionSource ? dynamicOptionStates[descriptor.optionSource] : undefined}
                onSet={(path, value) => {
                  if (!draftReady) return
                  setSuccess(null)
                  setDraft((current) => setSparsePath(current, path, value))
                }}
                onInherit={(path) => {
                  if (!draftReady) return
                  setSuccess(null)
                  setDraft((current) => unsetSparsePath(current, path))
                }}
              />
            ))}
            {(() => {
              // Deprecated leaves are hidden from authoring; a value stored in
              // this scope is shown read-only so it can be removed.
              const storedDeprecated = (domainSpec.deprecatedPaths || []).filter((item) => (
                hasSparsePath(visibleDraft, [domainSpec.domain, ...item.path.split('.')])
              ))
              if (storedDeprecated.length === 0) return null
              return (
                <div className="border-t border-ide-border/40 px-4 py-3" data-testid="connector-profile-deprecated">
                  <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--status-warning-text)]">
                    <AlertTriangle size={11} /> Deprecated · no effect
                  </div>
                  <p className="mt-1 text-[10px] leading-relaxed text-ide-muted">
                    These stored values are still accepted for compatibility but no runtime route reads them. Remove them to keep this profile honest.
                  </p>
                  <div className="mt-2 space-y-1.5">
                    {storedDeprecated.map((item) => {
                      const leafPath = [domainSpec.domain, ...item.path.split('.')]
                      return (
                        <div key={item.path} className="flex items-center justify-between gap-2 rounded-lg border border-ide-border/50 px-2 py-1.5">
                          <div className="min-w-0">
                            <div className="truncate text-[11px] text-ide-text" title={item.note}>{item.label}</div>
                            <div className="truncate font-mono text-[9px] text-ide-muted">
                              {domainSpec.domain}.{item.path} = {displayValue(getSparsePath(visibleDraft, leafPath))}
                            </div>
                          </div>
                          <button
                            type="button"
                            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-ide-border/60 px-2 py-1 text-[9px] text-ide-muted hover:text-ide-text"
                            disabled={!draftReady || saving}
                            onClick={() => {
                              if (!draftReady) return
                              setSuccess(null)
                              setDraft((current) => unsetSparsePath(current, leafPath))
                            }}
                          >
                            <RotateCcw size={10} /> Remove
                          </button>
                        </div>
                      )
                    })}
                  </div>
                </div>
              )
            })()}
            {domainSpec.managedElsewherePaths?.length ? (
              <div className="border-t border-ide-border/40 px-4 py-3">
                <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-violet-200">
                  <LockKeyhole size={11} /> Managed elsewhere
                </div>
                <p className="mt-1 text-[10px] leading-relaxed text-ide-muted">
                  Runtime-owned force fields are visible in effective results when present but cannot be authored by Connector Profiles.
                </p>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {domainSpec.managedElsewherePaths.map((path) => (
                    <span key={path} className="rounded-full border border-violet-400/30 bg-violet-400/10 px-2 py-1 font-mono text-[9px] text-violet-200">
                      {path}
                    </span>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        )
      })}

      <div className="settings-save-bar settings-save-bar--embedded">
        <div className="min-w-0">
          <span className="settings-save-hint">
            {!authorityReady
              ? 'Use-site authority is not loaded.'
              : selectedOverride
                ? `Persisted ${activeScope.label.toLowerCase()} row · ${selectedOverride.content_hash.slice(0, 10)}`
                : `No persisted ${activeScope.label.toLowerCase()} row`}
          </span>
          <span className="mt-0.5 block text-[9px] text-ide-muted">Effective badges reflect the last saved backend preview.</span>
        </div>
        <div className="flex items-center gap-2">
          {dirty ? (
            <button
              type="button"
              className="inline-flex items-center gap-1 rounded-lg border border-ide-border/60 px-3 py-1.5 text-[10px] text-ide-muted hover:text-ide-text"
              disabled={saving}
              onClick={() => {
                if (!draftReady) return
                setDraft(cloneSparseConfigs(persistedConfigs))
              }}
            >
              <RotateCcw size={11} /> Revert draft
            </button>
          ) : null}
          <button
            type="button"
            className="settings-save-btn"
            disabled={saving || loading || !authorityReady || !draftReady || !dirty}
            onClick={() => void handleSave()}
          >
            {saving ? <><Loader2 size={14} className="animate-spin" />Saving...</> : <><Save size={14} />Save {activeScope.label} change</>}
          </button>
        </div>
      </div>
    </div>
  )
}
