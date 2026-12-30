import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, Loader2, Plus, RefreshCw, Save, ShieldCheck, Trash2 } from 'lucide-react'
import { isAxiosError } from 'axios'

import apiClient, {
  type ToolAuthorizationDocument,
  type ToolAuthorizationEffect,
  type ToolAuthorizationEffectiveResponse,
  type ToolAuthorizationRule,
} from '../../../api/client'
import type { ConnectorTool } from '../../../api/integrationOps.contract'
import { useTranslation, type TranslationKey } from '../../../locales'
import { loadToolDiscoveryCached } from '../../../resources/toolDiscoveryResource'
import {
  buildAuthorizationRule,
  buildToolAuthorizationOptions,
  isProjectedAuthorizationRule,
  resolveAuthorizationConnectorInstanceId,
  ruleScope,
  type ToolAuthorizationRuleScope,
  type ToolAuthorizationToolOption,
  validateAuthorizationRules,
} from './toolAuthorizationModel'

interface ToolAuthorizationEditorProps {
  connector: Record<string, unknown> | null | undefined
  connectorInstanceId?: string | null
  connectorTools?: ConnectorTool[]
  compact?: boolean
}

interface EditableRule {
  key: string
  scope: ToolAuthorizationRuleScope
  toolName: string
  action: string
  effect: ToolAuthorizationEffect
}

const EFFECTS: ToolAuthorizationEffect[] = ['allow', 'ask', 'deny']
let nextRuleKey = 0

function newRuleKey(): string {
  nextRuleKey += 1
  return `authorization-rule-${nextRuleKey}`
}

function editableRuleFromDocumentRule(rule: ToolAuthorizationRule): EditableRule {
  return {
    key: newRuleKey(),
    scope: ruleScope(rule),
    toolName: rule.tool_name || '',
    action: rule.action || '',
    effect: rule.effect,
  }
}

function emptyEditableRule(tools: ToolAuthorizationToolOption[]): EditableRule {
  const firstTool = tools[0]
  return {
    key: newRuleKey(),
    scope: 'connector',
    toolName: firstTool?.name || '',
    action: firstTool?.actions[0] || '',
    effect: 'ask',
  }
}

function connectorIdCandidates(connector: Record<string, unknown> | null | undefined): string[] {
  return [connector?.id, connector?.definition_id, connector?.connector_id]
    .filter((value): value is string => typeof value === 'string' && Boolean(value.trim()))
    .map((value) => value.trim().toLowerCase())
}

function discoveredToolsForConnector(
  discoveredTools: Array<Record<string, unknown>>,
  connector: Record<string, unknown> | null | undefined,
): Array<Record<string, unknown>> {
  const connectorIds = new Set(connectorIdCandidates(connector))
  return discoveredTools.filter((tool) => {
    const metadata = tool.metadata && typeof tool.metadata === 'object' && !Array.isArray(tool.metadata)
      ? tool.metadata as Record<string, unknown>
      : {}
    const connectorId = typeof metadata.connector_id === 'string' ? metadata.connector_id.trim().toLowerCase() : ''
    return Boolean(connectorId && connectorIds.has(connectorId))
  })
}

function statusFromError(error: unknown): number | null {
  return isAxiosError(error) ? error.response?.status ?? null : null
}

function detailCodeFromError(error: unknown): string | null {
  if (!isAxiosError(error)) return null
  const body = error.response?.data
  const detail = body && typeof body === 'object' && 'detail' in body ? (body as { detail?: unknown }).detail : null
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    for (const key of ['reason', 'code', 'error']) {
      const value = (detail as Record<string, unknown>)[key]
      if (typeof value === 'string' && value.trim()) return value.trim()
    }
  }
  return null
}

function ruleScopeLabelKey(scope: ToolAuthorizationRuleScope) {
  if (scope === 'connector') return 'connectorDetails.authorization.scopes.connector' as const
  if (scope === 'tool') return 'connectorDetails.authorization.scopes.tool' as const
  return 'connectorDetails.authorization.scopes.action' as const
}

function effectLabelKey(effect: ToolAuthorizationEffect) {
  return `connectorDetails.authorization.effects.${effect}` as const
}

const MATCHED_SCOPE_LABEL_KEYS: Record<string, TranslationKey> = {
  connector_instance_tool_action: 'connectorDetails.authorization.matchedScopes.connector_instance_tool_action',
  connector_instance_tool: 'connectorDetails.authorization.matchedScopes.connector_instance_tool',
  connector_instance: 'connectorDetails.authorization.matchedScopes.connector_instance',
  tool_action: 'connectorDetails.authorization.matchedScopes.tool_action',
  tool: 'connectorDetails.authorization.matchedScopes.tool',
  baseline: 'connectorDetails.authorization.matchedScopes.baseline',
}

const VALIDATION_LABEL_KEYS: Record<string, TranslationKey> = {
  action_without_tool: 'connectorDetails.authorization.validation.action_without_tool',
  empty_scope: 'connectorDetails.authorization.validation.empty_scope',
  invalid_connector_instance_id: 'connectorDetails.authorization.validation.invalid_connector_instance_id',
  invalid_tool_name: 'connectorDetails.authorization.validation.invalid_tool_name',
  invalid_action: 'connectorDetails.authorization.validation.invalid_action',
  duplicate_scope: 'connectorDetails.authorization.validation.duplicate_scope',
}

function matchedScopeLabelKey(matchedScope: string): TranslationKey {
  const normalized = matchedScope.replaceAll('+', '_')
  return MATCHED_SCOPE_LABEL_KEYS[normalized] || 'connectorDetails.authorization.matchedScopes.baseline'
}

function equivalentTargetLabel(target: { tool_name: string; action?: string | null }): string {
  return target.action ? `${target.tool_name} · ${target.action}` : target.tool_name
}

export default function ToolAuthorizationEditor({
  connector,
  connectorInstanceId: explicitConnectorInstanceId,
  connectorTools: connectorToolsProp,
  compact = false,
}: ToolAuthorizationEditorProps) {
  const { t } = useTranslation()
  const connectorInstanceId = useMemo(
    () => resolveAuthorizationConnectorInstanceId(connector, explicitConnectorInstanceId),
    [connector, explicitConnectorInstanceId],
  )
  const [document, setDocument] = useState<ToolAuthorizationDocument | null>(null)
  const [baseline, setBaseline] = useState<ToolAuthorizationEffect>('ask')
  const [rules, setRules] = useState<EditableRule[]>([])
  const [tools, setTools] = useState<ToolAuthorizationToolOption[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [staleConflict, setStaleConflict] = useState(false)
  const [preview, setPreview] = useState<ToolAuthorizationEffectiveResponse | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewToolName, setPreviewToolName] = useState('')
  const [previewAction, setPreviewAction] = useState('')

  const toolNames = useMemo(() => new Set(tools.map((tool) => tool.name)), [tools])

  const applyLoadedDocument = useCallback((loaded: ToolAuthorizationDocument, loadedTools: ToolAuthorizationToolOption[]) => {
    const names = new Set(loadedTools.map((tool) => tool.name))
    setDocument(loaded)
    setBaseline(loaded.baseline)
    setRules(
      loaded.rules
        .filter((rule) => isProjectedAuthorizationRule(rule, connectorInstanceId, names))
        .map(editableRuleFromDocumentRule),
    )
    setStaleConflict(false)
    setPreview(null)
  }, [connectorInstanceId])

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    setSuccess(null)
    try {
      const connectorId = typeof connector?.id === 'string' ? connector.id : ''
      const [documentResponse, connectorToolResponse, discovery] = await Promise.all([
        apiClient.getToolAuthorization(),
        connectorToolsProp
          ? Promise.resolve({ connector_id: connectorId, tools: connectorToolsProp })
          : connectorId
            ? apiClient.listConnectorTools(connectorId).catch(() => ({ connector_id: connectorId, tools: [] as ConnectorTool[] }))
            : Promise.resolve({ connector_id: '', tools: [] as ConnectorTool[] }),
        loadToolDiscoveryCached().catch(() => ({ utcpTools: [], userTools: [], categoryTree: [] })),
      ])
      const discoveredTools = [
        ...(discovery.utcpTools as Array<Record<string, unknown>>),
        ...(discovery.userTools as Array<Record<string, unknown>>),
      ]
      const connectorDiscoveredTools = discoveredToolsForConnector(discoveredTools, connector)
      const loadedTools = buildToolAuthorizationOptions(
        connectorToolResponse.tools || [],
        connectorDiscoveredTools.length > 0 ? connectorDiscoveredTools : discoveredTools,
        connector,
      )
      setTools(loadedTools)
      setPreviewToolName((current) => current || loadedTools[0]?.name || '')
      setPreviewAction((current) => current || loadedTools[0]?.actions[0] || '')
      applyLoadedDocument(documentResponse.document, loadedTools)
    } catch (loadError) {
      console.error('Failed to load tool authorization editor:', loadError)
      setError(t('connectorDetails.authorization.messages.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [applyLoadedDocument, connector, connectorToolsProp, t])

  useEffect(() => {
    void load()
  }, [load])

  const selectedPreviewTool = tools.find((tool) => tool.name === previewToolName) || null
  const canUseConnectorScope = Boolean(connectorInstanceId)
  const updateRule = (key: string, patch: Partial<EditableRule>) => {
    setRules((current) => current.map((rule) => {
      if (rule.key !== key) return rule
      const next = { ...rule, ...patch }
      if (patch.scope === 'connector') return { ...next, toolName: '', action: '' }
      if (patch.scope === 'tool') return { ...next, action: '' }
      if (patch.toolName !== undefined && patch.toolName !== rule.toolName) {
        const selected = tools.find((tool) => tool.name === patch.toolName)
        return { ...next, action: selected?.actions[0] || '' }
      }
      return next
    }))
    setSuccess(null)
  }

  const projectedRules = useMemo(() => rules.map((rule) => buildAuthorizationRule(
    rule.scope,
    connectorInstanceId,
    rule.toolName,
    rule.action,
    rule.effect,
  )), [connectorInstanceId, rules])

  const validationError = useMemo(() => validateAuthorizationRules(projectedRules), [projectedRules])
  const hasChanges = useMemo(() => {
    if (!document) return false
    const currentProjected = document.rules.filter((rule) => isProjectedAuthorizationRule(rule, connectorInstanceId, toolNames))
    return baseline !== document.baseline || JSON.stringify(projectedRules) !== JSON.stringify(currentProjected)
  }, [baseline, connectorInstanceId, document, projectedRules, toolNames])

  const save = async () => {
    if (!document || validationError) return
    setSaving(true)
    setError(null)
    setSuccess(null)
    setStaleConflict(false)
    try {
      const retainedRules = document.rules.filter((rule) => !isProjectedAuthorizationRule(rule, connectorInstanceId, toolNames))
      const response = await apiClient.updateToolAuthorization({
        expected_revision: document.revision,
        baseline,
        rules: [...retainedRules, ...projectedRules],
      })
      applyLoadedDocument(response.document, tools)
      setSuccess(t('connectorDetails.authorization.messages.saved'))
    } catch (saveError) {
      console.error('Failed to save tool authorization document:', saveError)
      if (statusFromError(saveError) === 409) {
        setStaleConflict(true)
        setError(t('connectorDetails.authorization.messages.staleWrite', {
          reason: detailCodeFromError(saveError) || 'revision_conflict',
        }))
      } else {
        setError(t('connectorDetails.authorization.messages.saveFailed'))
      }
    } finally {
      setSaving(false)
    }
  }

  const loadEffectivePreview = async () => {
    if (!previewToolName) return
    setPreviewLoading(true)
    setError(null)
    try {
      const response = await apiClient.getEffectiveToolAuthorization({
        ...(connectorInstanceId ? { connector_instance_id: connectorInstanceId } : {}),
        tool_name: previewToolName,
        ...(previewAction ? { action: previewAction } : {}),
      })
      setPreview(response)
    } catch (previewError) {
      console.error('Failed to preview tool authorization:', previewError)
      setError(t('connectorDetails.authorization.messages.previewFailed'))
    } finally {
      setPreviewLoading(false)
    }
  }

  if (loading) {
    return (
      <div className="flex min-h-[180px] items-center justify-center gap-2 text-xs text-ide-muted">
        <Loader2 size={16} className="animate-spin" />
        {t('connectorDetails.authorization.loading')}
      </div>
    )
  }

  return (
    <section className={compact ? 'mt-3 rounded-xl border border-ide-border p-3' : 'rounded-xl border border-ide-border p-4'}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-sm font-semibold text-ide-text">
            <ShieldCheck size={16} className="text-ide-accent" />
            {t('connectorDetails.authorization.title')}
          </div>
          <p className="mt-1 max-w-3xl text-xs leading-5 text-ide-muted">
            {t('connectorDetails.authorization.description')}
          </p>
          {compact && <p className="mt-1 text-[10px] text-ide-muted">{t('connectorDetails.authorization.baseline')}</p>}
        </div>
        {document && (
          <div className="text-right text-[10px] text-ide-muted">
            <div>{t('connectorDetails.authorization.revision', { revision: document.revision })}</div>
            <div className="max-w-[240px] truncate font-mono" title={document.digest}>{document.digest}</div>
          </div>
        )}
      </div>

      <div className="mt-3 grid gap-2 rounded-lg border border-ide-border bg-ide-bg p-3 text-[11px] leading-5 text-ide-muted md:grid-cols-3">
        <p><strong className="text-ide-text">{t('connectorDetails.authorization.effects.allow')}:</strong> {t('connectorDetails.authorization.effectHelp.allow')}</p>
        <p><strong className="text-ide-text">{t('connectorDetails.authorization.effects.ask')}:</strong> {t('connectorDetails.authorization.effectHelp.ask')}</p>
        <p><strong className="text-ide-text">{t('connectorDetails.authorization.effects.deny')}:</strong> {t('connectorDetails.authorization.effectHelp.deny')}</p>
      </div>
      <p className="mt-2 text-[10px] leading-4 text-ide-muted">{t('connectorDetails.authorization.centralGateNote')}</p>

      <div className="mt-4">
        <label className="mb-1 block text-[10px] font-semibold uppercase tracking-[0.12em] text-ide-muted">
          {t('connectorDetails.authorization.baseline')}
        </label>
        <select value={baseline} disabled={compact} onChange={(event) => setBaseline(event.target.value as ToolAuthorizationEffect)} className="settings-select w-full max-w-xs text-xs disabled:opacity-60">
          {EFFECTS.map((effect) => <option key={effect} value={effect}>{t(effectLabelKey(effect))}</option>)}
        </select>
      </div>

      <div className="mt-4 space-y-2">
        <div className="flex items-center justify-between gap-2">
          <div>
            <p className="text-xs font-semibold text-ide-text">{t('connectorDetails.authorization.rulesTitle')}</p>
            <p className="text-[10px] text-ide-muted">{connectorInstanceId ? t('connectorDetails.authorization.instanceProjection') : t('connectorDetails.authorization.globalProjection')}</p>
          </div>
          <button type="button" onClick={() => setRules((current) => [...current, { ...emptyEditableRule(tools), scope: canUseConnectorScope ? 'connector' : 'tool' }])} className="btn-secondary flex items-center gap-1.5 px-2.5 py-1.5 text-[10px]">
            <Plus size={12} />
            {t('connectorDetails.authorization.actions.addRule')}
          </button>
        </div>

        {rules.length === 0 ? (
          <div className="rounded-lg border border-dashed border-ide-border p-4 text-center text-xs text-ide-muted">
            {t('connectorDetails.authorization.noRules')}
          </div>
        ) : rules.map((rule) => {
          const selectedTool = tools.find((tool) => tool.name === rule.toolName) || null
          const actionOptions = selectedTool?.actions || []
          return (
            <div key={rule.key} className="grid gap-2 rounded-lg border border-ide-border p-3 md:grid-cols-[150px_minmax(160px,1fr)_minmax(150px,1fr)_120px_auto]">
              <select value={rule.scope} onChange={(event) => updateRule(rule.key, { scope: event.target.value as ToolAuthorizationRuleScope })} className="settings-select text-xs">
                {(['connector', 'tool', 'action'] as ToolAuthorizationRuleScope[]).map((scope) => <option key={scope} value={scope} disabled={scope === 'connector' && !canUseConnectorScope}>{t(ruleScopeLabelKey(scope))}</option>)}
              </select>
              <select value={rule.toolName} disabled={rule.scope === 'connector'} onChange={(event) => updateRule(rule.key, { toolName: event.target.value })} className="settings-select text-xs disabled:opacity-50">
                <option value="">{t('connectorDetails.authorization.selectTool')}</option>
                {tools.map((tool) => <option key={tool.name} value={tool.name}>{tool.label}</option>)}
              </select>
              {actionOptions.length > 0 ? (
                <select value={rule.action} disabled={rule.scope !== 'action'} onChange={(event) => updateRule(rule.key, { action: event.target.value })} className="settings-select text-xs disabled:opacity-50">
                  <option value="">{t('connectorDetails.authorization.selectAction')}</option>
                  {actionOptions.map((action) => <option key={action} value={action}>{action}</option>)}
                </select>
              ) : (
                <input value={rule.action} disabled={rule.scope !== 'action'} onChange={(event) => updateRule(rule.key, { action: event.target.value })} placeholder={t('connectorDetails.authorization.actionPlaceholder')} className="settings-input text-xs disabled:opacity-50" />
              )}
              <select value={rule.effect} onChange={(event) => updateRule(rule.key, { effect: event.target.value as ToolAuthorizationEffect })} className="settings-select text-xs">
                {EFFECTS.map((effect) => <option key={effect} value={effect}>{t(effectLabelKey(effect))}</option>)}
              </select>
              <button type="button" onClick={() => setRules((current) => current.filter((item) => item.key !== rule.key))} className="btn-icon-danger justify-self-end p-2" title={t('connectorDetails.authorization.actions.removeRule')}>
                <Trash2 size={14} />
              </button>
            </div>
          )
        })}
      </div>

      {validationError && (
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-red-500/30 bg-red-500/5 p-3 text-xs text-red-500">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          {t(VALIDATION_LABEL_KEYS[validationError] || 'connectorDetails.authorization.validation.empty_scope')}
        </div>
      )}

      <div className="mt-4 rounded-xl border border-ide-border p-3">
        <p className="text-xs font-semibold text-ide-text">{t('connectorDetails.authorization.preview.title')}</p>
        <p className="mt-1 text-[10px] text-ide-muted">{t('connectorDetails.authorization.preview.description')}</p>
        <div className="mt-3 grid gap-2 md:grid-cols-[minmax(180px,1fr)_minmax(160px,1fr)_auto]">
          <select value={previewToolName} onChange={(event) => {
            const name = event.target.value
            const tool = tools.find((item) => item.name === name)
            setPreviewToolName(name)
            setPreviewAction(tool?.actions[0] || '')
            setPreview(null)
          }} className="settings-select text-xs">
            <option value="">{t('connectorDetails.authorization.selectTool')}</option>
            {tools.map((tool) => <option key={tool.name} value={tool.name}>{tool.label}</option>)}
          </select>
          {(selectedPreviewTool?.actions.length || 0) > 0 ? (
            <select value={previewAction} onChange={(event) => { setPreviewAction(event.target.value); setPreview(null) }} className="settings-select text-xs">
              <option value="">{t('connectorDetails.authorization.preview.toolDefault')}</option>
              {selectedPreviewTool?.actions.map((action) => <option key={action} value={action}>{action}</option>)}
            </select>
          ) : (
            <input value={previewAction} onChange={(event) => { setPreviewAction(event.target.value); setPreview(null) }} placeholder={t('connectorDetails.authorization.actionPlaceholder')} className="settings-input text-xs" />
          )}
          <button type="button" disabled={!previewToolName || previewLoading} onClick={() => void loadEffectivePreview()} className="btn-secondary flex items-center justify-center gap-1.5 px-3 py-2 text-xs disabled:opacity-50">
            {previewLoading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
            {t('connectorDetails.authorization.preview.action')}
          </button>
        </div>
        {preview && (
          <div className="mt-3 grid gap-2 rounded-lg bg-ide-bg p-3 text-[11px] md:grid-cols-3">
            <div><span className="text-ide-muted">{t('connectorDetails.authorization.preview.effect')}</span><div className="font-semibold text-ide-text">{t(effectLabelKey(preview.effect))}</div></div>
            <div><span className="text-ide-muted">{t('connectorDetails.authorization.preview.matchedScope')}</span><div className="font-semibold text-ide-text">{t(matchedScopeLabelKey(preview.matched_scope))}</div></div>
            <div><span className="text-ide-muted">{t('connectorDetails.authorization.preview.policyRevision')}</span><div className="font-semibold text-ide-text">{preview.policy_revision}</div></div>
            {preview.equivalent_target && (
              <div className="md:col-span-3" data-testid="tool-authorization-preview-equivalent-target">
                <span className="text-ide-muted">{t('connectorDetails.authorization.preview.equivalentTarget')}</span>
                <div className="font-semibold text-ide-text">{equivalentTargetLabel(preview.equivalent_target)}</div>
                <p className="mt-1 text-[10px] text-ide-muted">{t('connectorDetails.authorization.preview.equivalentHint')}</p>
              </div>
            )}
          </div>
        )}
      </div>

      {error && <div className="mt-3 rounded-lg border border-red-500/30 bg-red-500/5 p-3 text-xs text-red-500">{error}</div>}
      {success && <div className="mt-3 rounded-lg border border-green-500/30 bg-green-500/5 p-3 text-xs text-green-500">{success}</div>}
      {staleConflict && (
        <button type="button" onClick={() => void load()} className="mt-3 btn-secondary flex items-center gap-1.5 px-3 py-2 text-xs">
          <RefreshCw size={13} />
          {t('connectorDetails.authorization.actions.reloadLatest')}
        </button>
      )}

      <div className="mt-4 flex justify-end">
        <button type="button" disabled={!hasChanges || Boolean(validationError) || saving} onClick={() => void save()} className="btn-primary flex items-center gap-1.5 px-4 py-2 text-xs disabled:opacity-50">
          {saving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
          {saving ? t('connectorDetails.authorization.actions.saving') : t('connectorDetails.authorization.actions.save')}
        </button>
      </div>
    </section>
  )
}
