import { AlertTriangle, CheckCircle2, Loader2, Network, ShieldCheck } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'

import apiClient from '../../api/client'
import type { ConnectorProfileScopeType, ConnectorUseSiteOverride } from '../../api/connectorProfiles.contract'
import type { ConnectorProfileUseSiteContext } from '../../stores/uiStore'
import ConnectorProfileUseSiteSettings from './ConnectorProfileUseSiteSettings'
import WorldConnectorPanel from './WorldConnectorPanel'
import GenerateConnectorSettingsSurface from './shared/GenerateConnectorSettingsSurface'
import { resolveConnectorIdForProfileAuthoring } from './shared/connectorProfileAuthoringContract'
import {
  cloneSparseConfigs,
  isSparseConfigs,
  pruneSparseConfigs,
  setSparsePath,
} from './shared/connectorProfileSparse'

type SpecialConnectorDomain = 'generate' | 'world'

type AnyConnector = Record<string, any> | null | undefined

interface SpecialConnectorUseSiteSettingsProps {
  connector: AnyConnector
  context: ConnectorProfileUseSiteContext
  domain: SpecialConnectorDomain
}

interface UseSiteScope {
  type: ConnectorProfileScopeType
  key: string
  label: string
  description: string
}

function errorMessage(error: unknown): string {
  const candidate = error as { response?: { data?: { detail?: unknown } }; message?: string }
  const detail = candidate.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map((item) => String(item)).join('; ')
  return candidate.message || 'Failed to apply the binding set to this use-site.'
}

function findExactOverride(
  overrides: ConnectorUseSiteOverride[],
  context: ConnectorProfileUseSiteContext,
  connectorId: string,
  scope: UseSiteScope,
): ConnectorUseSiteOverride | null {
  return overrides.find((item) => (
    item.ai_instance_id === context.aiInstanceId
    && item.processor_id === context.processorId
    && item.connector_id === connectorId
    && item.scope_type === scope.type
    && item.scope_key === scope.key
  )) || null
}

export default function SpecialConnectorUseSiteSettings({
  connector,
  context,
  domain,
}: SpecialConnectorUseSiteSettingsProps) {
  const connectorId = useMemo(() => resolveConnectorIdForProfileAuthoring(connector), [connector])
  const explicitContext = useMemo(() => {
    const aiInstanceId = context.aiInstanceId.trim()
    const processorId = context.processorId.trim()
    const nodeId = context.nodeId?.trim() || null
    return aiInstanceId && processorId ? { aiInstanceId, processorId, nodeId } : null
  }, [context.aiInstanceId, context.nodeId, context.processorId])
  const scopes = useMemo<UseSiteScope[]>(() => {
    if (!explicitContext) return []
    const values: UseSiteScope[] = [{
      type: 'processor',
      key: 'processor',
      label: 'Processor',
      description: 'This AI whenever it uses this shared Processor.',
    }]
    if (explicitContext.nodeId) {
      values.push({
        type: 'node',
        key: `node:${explicitContext.nodeId}`,
        label: 'Node',
        description: 'Only this exact graph node.',
      })
    }
    return values
  }, [explicitContext])
  const [activeScopeKey, setActiveScopeKey] = useState(() => (
    explicitContext?.nodeId ? `node:${explicitContext.nodeId}` : 'processor'
  ))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [savedPreference, setSavedPreference] = useState<string | null>(null)
  const [savedScopeKey, setSavedScopeKey] = useState<string | null>(null)
  const [savedContentHash, setSavedContentHash] = useState<string | null>(null)
  const [typedEditorReloadToken, setTypedEditorReloadToken] = useState(0)

  useEffect(() => {
    const preferredKey = explicitContext?.nodeId ? `node:${explicitContext.nodeId}` : 'processor'
    setActiveScopeKey(preferredKey)
    setError(null)
    setSuccess(null)
    setSavedPreference(null)
    setSavedScopeKey(null)
    setSavedContentHash(null)
    setTypedEditorReloadToken(0)
  }, [connectorId, explicitContext?.aiInstanceId, explicitContext?.nodeId, explicitContext?.processorId])

  const activeScope = scopes.find((scope) => scope.key === activeScopeKey) || scopes[0]
  const applyLabel = activeScope?.type === 'node' ? 'Use for this node' : 'Use for this Processor'

  const applyBindingSet = useCallback(async (bindingSetName: string) => {
    const normalizedName = bindingSetName.trim()
    if (!explicitContext || !connectorId || !activeScope || !normalizedName) {
      throw new Error('Exact use-site authority and binding name are required.')
    }
    setSaving(true)
    setError(null)
    setSuccess(null)
    try {
      const response = await apiClient.listAIConnectorUseSiteOverrides(
        explicitContext.aiInstanceId,
        explicitContext.processorId,
      )
      const existing = findExactOverride(response.overrides || [], explicitContext, connectorId, activeScope)
      const existingConfigs = existing?.configs || {}
      if (!isSparseConfigs(existingConfigs)) {
        throw new Error('Existing Connector Profile override configs are malformed.')
      }
      const merged = pruneSparseConfigs(setSparsePath(
        cloneSparseConfigs(existingConfigs),
        [domain, 'preferred_binding_set'],
        normalizedName,
      ))
      if (!isSparseConfigs(merged)) {
        throw new Error('Connector Profile override configs must map each domain to a sparse object.')
      }
      const saved = await apiClient.upsertAIConnectorUseSiteOverride(explicitContext.aiInstanceId, {
        processor_id: explicitContext.processorId,
        scope_type: activeScope.type,
        scope_key: activeScope.key,
        connector_id: connectorId,
        configs: merged,
      })
      if (
        saved.ai_instance_id !== explicitContext.aiInstanceId
        || saved.processor_id !== explicitContext.processorId
        || saved.connector_id !== connectorId
        || saved.scope_type !== activeScope.type
        || saved.scope_key !== activeScope.key
        || !isSparseConfigs(saved.configs)
      ) {
        throw new Error('Saved Connector Profile override does not match the requested use-site authority.')
      }
      const persistedPreference = saved.configs[domain]?.preferred_binding_set
      if (persistedPreference !== normalizedName) {
        throw new Error('Saved Connector Profile override did not retain the selected binding set.')
      }
      setSavedPreference(normalizedName)
      setSavedScopeKey(activeScope.key)
      setSavedContentHash(saved.content_hash)
      setTypedEditorReloadToken((current) => current + 1)
      setSuccess(`${normalizedName} now applies at ${activeScope.label.toLowerCase()} scope.`)
    } catch (caught) {
      setError(errorMessage(caught))
      throw caught
    } finally {
      setSaving(false)
    }
  }, [activeScope, connectorId, domain, explicitContext])

  if (!explicitContext || !connectorId || !activeScope) {
    return (
      <div className="m-2 rounded-xl border border-dashed border-ide-border/60 px-4 py-5 text-xs leading-relaxed text-ide-muted">
        The dedicated Connector interface requires an explicit AI × Processor use-site context.
      </div>
    )
  }

  return (
    <div className="space-y-4" data-special-connector-use-site={domain}>
      <section className="m-2 rounded-xl border border-ide-accent/30 bg-ide-accent/5 p-4" data-testid="special-connector-owner-boundary">
        <div className="flex items-start gap-3">
          <ShieldCheck size={18} className="mt-0.5 shrink-0 text-ide-accent" />
          <div className="min-w-0 flex-1">
            <h3 className="text-sm font-semibold text-ide-text">Dedicated {domain === 'generate' ? 'Generate Browser' : 'World Workbench'}</h3>
            <p className="mt-1 text-xs leading-relaxed text-ide-muted">
              {domain === 'generate'
                ? 'Save creates or updates a dedicated binding set for this scope and applies it here. Other processors and User Default are unchanged. Credentials and tasks remain shared user-owned assets.'
                : 'Binding-set contents, engine/route editing, credentials, tasks, and User Default remain shared user-owned assets.'}
              {' '}The use-site selection is stored as <span className="font-mono">{domain}.preferred_binding_set</span> in the exact AI × Processor/node override.
            </p>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-stretch gap-2" role="tablist" aria-label="Binding-set application scope">
          {scopes.map((scope) => (
            <button
              key={scope.key}
              type="button"
              role="tab"
              aria-selected={activeScope.key === scope.key}
              className={activeScope.key === scope.key
                ? 'rounded-lg border border-ide-accent/60 bg-ide-accent/10 px-3 py-2 text-left text-ide-text'
                : 'rounded-lg border border-ide-border/60 px-3 py-2 text-left text-ide-muted hover:text-ide-text'}
              onClick={() => {
                setActiveScopeKey(scope.key)
                setError(null)
                setSuccess(null)
              }}
              disabled={saving}
            >
              <span className="block text-xs font-semibold">{scope.label}</span>
              <span className="mt-0.5 block text-[10px]">{scope.description}</span>
            </button>
          ))}
          <div className="ml-auto flex min-w-[220px] items-center gap-2 rounded-lg border border-ide-border/50 bg-ide-panel/60 px-3 py-2 text-[10px] text-ide-muted">
            <Network size={14} className="shrink-0" />
            <span className="min-w-0 truncate">AI {explicitContext.aiInstanceId} · {activeScope.label} {activeScope.key}</span>
          </div>
        </div>
        {saving && <div className="mt-3 flex items-center gap-2 text-xs text-ide-muted"><Loader2 size={13} className="animate-spin" />Saving exact use-site preference…</div>}
        {savedPreference && savedScopeKey === activeScope.key ? (
          <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-ide-accent/30 bg-ide-accent/10 px-3 py-2 text-xs text-ide-text" data-testid="special-use-site-saved-preference">
            <CheckCircle2 size={14} className="shrink-0 text-ide-accent" />
            <span>Current {activeScope.label.toLowerCase()} binding: <strong>{savedPreference}</strong></span>
            {savedContentHash ? <span className="font-mono text-[9px] text-ide-muted">{savedContentHash.slice(0, 10)}</span> : null}
          </div>
        ) : null}
        {error && <div role="alert" className="mt-3 flex items-start gap-2 text-xs text-ide-error"><AlertTriangle size={14} className="mt-0.5 shrink-0" />{error}</div>}
        {success && <div role="status" className="mt-3 flex items-start gap-2 text-xs text-ide-success"><CheckCircle2 size={14} className="mt-0.5 shrink-0" />{success}</div>}
      </section>

      {domain === 'generate' ? (
        <GenerateConnectorSettingsSurface
          connector={connector}
          presentation="use_site"
          useSiteContext={{ ...explicitContext, nodeId: activeScope.type === 'node' ? explicitContext.nodeId : null }}
          onProcessorActivate={applyBindingSet}
          processorActivationLabel={applyLabel}
        />
      ) : (
        <WorldConnectorPanel
          embedded
          platform
          connector={connector}
          onProcessorActivate={applyBindingSet}
          processorActivationLabel={applyLabel}
        />
      )}

      <section className="m-2 rounded-xl border border-ide-border/60 bg-ide-panel/30 p-3">
        <div className="mb-3">
          <h3 className="text-xs font-semibold text-ide-text">Additional inherited overrides</h3>
          <p className="mt-1 text-[10px] leading-relaxed text-ide-muted">
            Use the typed sparse editor for policy fields, inheritance resets, provenance, and restriction receipts.
          </p>
        </div>
        <ConnectorProfileUseSiteSettings
          connector={connector}
          context={explicitContext}
          preferredScopeKey={activeScope.key}
          reloadToken={typedEditorReloadToken}
        />
      </section>
    </div>
  )
}
