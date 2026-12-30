import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Link2,
  Loader2,
  RefreshCw,
  Save,
  SlidersHorizontal,
  Unlink,
} from 'lucide-react'

import apiClient from '../../api/client'
import type {
  ConnectorConnectionBinding,
  ConnectorProfileAssignment,
  ConnectorProfileDetail,
  ConnectorProfileEffectivePreview,
  ConnectorProfileSummary,
  ConnectorProfileTrackingMode,
} from '../../api/connectorProfiles.contract'
import type { Connector } from '../../api/integrationOps.contract'
import ConnectorProfileEffectivePreviewPanel from '../connectors/ConnectorProfileEffectivePreviewPanel'

interface AIConnectorProfilePanelProps {
  aiInstanceId: string
}

interface ActiveConnectionOption {
  connectorId: string
  connectorInstanceId: string
  displayName: string
  status: string
  expiresAt?: string | null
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
  return candidate.message || 'Connector Profile operation failed.'
}

function toActiveConnectionOption(connector: Connector): ActiveConnectionOption | null {
  const connectorInstanceId = connector.connector_instance_id?.trim()
  if (!connectorInstanceId) return null
  const connectorId = (connector.definition_id || connector.id || '').trim()
  if (!connectorId) return null
  return {
    connectorId,
    connectorInstanceId,
    displayName: connector.display_name || connectorId,
    status: connector.status || (connector.is_connected ? 'connected' : 'active'),
    expiresAt: connector.expires_at || null,
  }
}

export default function AIConnectorProfilePanel({ aiInstanceId }: AIConnectorProfilePanelProps) {
  const [profiles, setProfiles] = useState<ConnectorProfileSummary[]>([])
  const [selectedProfile, setSelectedProfile] = useState<ConnectorProfileDetail | null>(null)
  const [assignment, setAssignment] = useState<ConnectorProfileAssignment | null>(null)
  const [bindings, setBindings] = useState<ConnectorConnectionBinding[]>([])
  const [activeConnectors, setActiveConnectors] = useState<Connector[]>([])
  const [selectedProfileId, setSelectedProfileId] = useState('')
  const [trackingMode, setTrackingMode] = useState<ConnectorProfileTrackingMode>('follow_latest')
  const [pinnedRevisionId, setPinnedRevisionId] = useState('')
  const [selectedInstances, setSelectedInstances] = useState<Record<string, string>>({})
  const [preview, setPreview] = useState<ConnectorProfileEffectivePreview | null>(null)
  const [loading, setLoading] = useState(true)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [pendingAction, setPendingAction] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const refreshPreview = useCallback(async () => {
    setPreviewLoading(true)
    try {
      setPreview(await apiClient.previewEffectiveConnectorProfile({ ai_instance_id: aiInstanceId }))
    } catch (caught) {
      setError(errorMessage(caught))
      setPreview(null)
    } finally {
      setPreviewLoading(false)
    }
  }, [aiInstanceId])

  const loadProfileDetail = useCallback(async (profileId: string) => {
    if (!profileId) {
      setSelectedProfile(null)
      setPinnedRevisionId('')
      return
    }
    try {
      const detail = await apiClient.getConnectorProfile(profileId)
      setSelectedProfile(detail)
      setPinnedRevisionId((current) => {
        if (current && detail.revisions.some((revision) => revision.revision_id === current)) return current
        return detail.latest_revision_id || detail.revisions.at(-1)?.revision_id || ''
      })
    } catch (caught) {
      setSelectedProfile(null)
      setError(errorMessage(caught))
    }
  }, [])

  const reload = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [profileResponse, nextAssignment, bindingResponse, activeResponse] = await Promise.all([
        apiClient.listConnectorProfiles(),
        apiClient.getAIConnectorProfileAssignment(aiInstanceId),
        apiClient.listAIConnectorConnectionBindings(aiInstanceId),
        apiClient.listActiveConnectors(),
      ])
      setProfiles(profileResponse.profiles)
      setAssignment(nextAssignment)
      setBindings(bindingResponse.bindings)
      setActiveConnectors(activeResponse.connectors)
      setSelectedProfileId(nextAssignment?.profile_id || '')
      setTrackingMode(nextAssignment?.tracking_mode || 'follow_latest')
      setPinnedRevisionId(nextAssignment?.pinned_revision_id || '')
      setSelectedInstances(Object.fromEntries(
        bindingResponse.bindings.map((binding) => [binding.connector_id, binding.connector_instance_id]),
      ))
      if (nextAssignment?.profile_id) {
        const detail = await apiClient.getConnectorProfile(nextAssignment.profile_id)
        setSelectedProfile(detail)
      } else {
        setSelectedProfile(null)
      }
      setPreview(await apiClient.previewEffectiveConnectorProfile({ ai_instance_id: aiInstanceId }))
    } catch (caught) {
      setError(errorMessage(caught))
    } finally {
      setLoading(false)
    }
  }, [aiInstanceId])

  useEffect(() => {
    void reload()
  }, [reload])

  const connectionOptions = useMemo(
    () => activeConnectors.map(toActiveConnectionOption).filter((value): value is ActiveConnectionOption => Boolean(value)),
    [activeConnectors],
  )
  const optionsByConnector = useMemo(() => {
    const result = new Map<string, ActiveConnectionOption[]>()
    connectionOptions.forEach((option) => {
      const current = result.get(option.connectorId) || []
      current.push(option)
      result.set(option.connectorId, current)
    })
    return result
  }, [connectionOptions])
  const boundByConnector = useMemo(
    () => new Map(bindings.map((binding) => [binding.connector_id, binding])),
    [bindings],
  )
  const connectionIds = useMemo(
    () => Array.from(new Set([...optionsByConnector.keys(), ...boundByConnector.keys()])).sort(),
    [boundByConnector, optionsByConnector],
  )

  const handleProfileSelection = (profileId: string) => {
    setSelectedProfileId(profileId)
    setTrackingMode('follow_latest')
    setPinnedRevisionId('')
    void loadProfileDetail(profileId)
  }

  const handleSaveAssignment = async () => {
    if (!selectedProfileId) {
      setError('Select a Connector Profile before saving the AI assignment.')
      return
    }
    if (trackingMode === 'pin_revision' && !pinnedRevisionId) {
      setError('Select an immutable revision before pinning this AI.')
      return
    }
    setPendingAction('assignment')
    setError(null)
    try {
      const next = await apiClient.assignAIConnectorProfile(aiInstanceId, {
        profile_id: selectedProfileId,
        tracking_mode: trackingMode,
        pinned_revision_id: trackingMode === 'pin_revision' ? pinnedRevisionId : null,
      })
      setAssignment(next)
      await refreshPreview()
    } catch (caught) {
      setError(errorMessage(caught))
    } finally {
      setPendingAction(null)
    }
  }

  const handleRemoveAssignment = async () => {
    setPendingAction('remove-assignment')
    setError(null)
    try {
      await apiClient.removeAIConnectorProfileAssignment(aiInstanceId)
      setAssignment(null)
      setSelectedProfileId('')
      setSelectedProfile(null)
      setTrackingMode('follow_latest')
      setPinnedRevisionId('')
      await refreshPreview()
    } catch (caught) {
      setError(errorMessage(caught))
    } finally {
      setPendingAction(null)
    }
  }

  const handleBindConnection = async (connectorId: string) => {
    const connectorInstanceId = selectedInstances[connectorId]
      || optionsByConnector.get(connectorId)?.[0]?.connectorInstanceId
    if (!connectorInstanceId) {
      setError(`No active ConnectorInstance is available for ${connectorId}.`)
      return
    }
    setPendingAction(`bind:${connectorId}`)
    setError(null)
    try {
      const binding = await apiClient.bindAIConnectorConnection(aiInstanceId, connectorId, {
        connector_instance_id: connectorInstanceId,
      })
      setBindings((current) => [...current.filter((item) => item.connector_id !== connectorId), binding])
      setSelectedInstances((current) => ({ ...current, [connectorId]: connectorInstanceId }))
      await refreshPreview()
    } catch (caught) {
      setError(errorMessage(caught))
    } finally {
      setPendingAction(null)
    }
  }

  const handleRemoveConnection = async (connectorId: string) => {
    setPendingAction(`remove:${connectorId}`)
    setError(null)
    try {
      await apiClient.removeAIConnectorConnectionBinding(aiInstanceId, connectorId)
      setBindings((current) => current.filter((item) => item.connector_id !== connectorId))
      await refreshPreview()
    } catch (caught) {
      setError(errorMessage(caught))
    } finally {
      setPendingAction(null)
    }
  }

  if (loading) {
    return (
      <section className="mt-5 border-t border-ide-border/40 pt-4" data-ai-connector-profile-panel>
        <div className="flex items-center gap-2 text-xs text-ide-muted">
          <Loader2 size={13} className="animate-spin" /> Loading Connector Profile assignment and Connections...
        </div>
      </section>
    )
  }

  return (
    <section className="mt-5 space-y-4 border-t border-ide-border/40 pt-4" data-ai-connector-profile-panel>
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-2">
          <SlidersHorizontal size={14} className="mt-0.5 shrink-0 text-ide-accent" />
          <div className="min-w-0">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-ide-text">Connector Profile</h3>
            <p className="mt-0.5 text-[10px] leading-relaxed text-ide-muted">
              Assign a reusable settings Profile. Connection accounts remain separate ConnectorInstance bindings.
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => void reload()}
          disabled={Boolean(pendingAction)}
          className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-ide-border/60 px-2 py-1 text-[10px] text-ide-muted hover:text-ide-text disabled:opacity-50"
        >
          <RefreshCw size={11} /> Reload
        </button>
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-3 py-2 text-[11px] text-[var(--status-danger-text)]">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> {error}
        </div>
      )}

      <div className="rounded-xl border border-ide-border/50 bg-ide-bg/30 p-3">
        <div className="text-[10px] font-semibold uppercase tracking-wider text-ide-muted">Settings Profile assignment</div>
        <div className="mt-2 grid gap-2">
          <select
            value={selectedProfileId}
            onChange={(event) => handleProfileSelection(event.target.value)}
            className="w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-xs text-ide-text"
          >
            <option value="">Provider/user defaults only</option>
            {profiles.map((profile) => (
              <option key={profile.profile_id} value={profile.profile_id}>
                {profile.name}{profile.latest_revision_number ? ` · revision ${profile.latest_revision_number}` : ''}
              </option>
            ))}
          </select>

          {selectedProfileId && (
            <div className="grid gap-2 sm:grid-cols-2">
              <select
                value={trackingMode}
                onChange={(event) => setTrackingMode(event.target.value as ConnectorProfileTrackingMode)}
                className="w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-xs text-ide-text"
              >
                <option value="follow_latest">Follow latest revision</option>
                <option value="pin_revision">Pin immutable revision</option>
              </select>
              {trackingMode === 'pin_revision' && (
                <select
                  value={pinnedRevisionId}
                  onChange={(event) => setPinnedRevisionId(event.target.value)}
                  className="w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-xs text-ide-text"
                >
                  <option value="">Select revision</option>
                  {(selectedProfile?.revisions || []).map((revision) => (
                    <option key={revision.revision_id} value={revision.revision_id}>
                      Revision {revision.revision_number} · {revision.content_hash.slice(0, 10)}
                    </option>
                  ))}
                </select>
              )}
            </div>
          )}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void handleSaveAssignment()}
            disabled={!selectedProfileId || Boolean(pendingAction)}
            className="inline-flex items-center gap-1 rounded-lg bg-ide-accent px-3 py-1.5 text-[11px] font-medium text-[color:var(--on-accent-fill)] disabled:opacity-50"
          >
            {pendingAction === 'assignment' ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />}
            Save assignment
          </button>
          {assignment && (
            <button
              type="button"
              onClick={() => void handleRemoveAssignment()}
              disabled={Boolean(pendingAction)}
              className="inline-flex items-center gap-1 rounded-lg border border-ide-border/60 px-3 py-1.5 text-[11px] text-ide-muted hover:text-ide-text disabled:opacity-50"
            >
              <Unlink size={12} /> Use defaults only
            </button>
          )}
        </div>
      </div>

      <div className="rounded-xl border border-ide-border/50 bg-ide-bg/30 p-3">
        <div className="flex items-start gap-2">
          <Link2 size={13} className="mt-0.5 shrink-0 text-emerald-300" />
          <div>
            <div className="text-[10px] font-semibold uppercase tracking-wider text-ide-muted">Connection bindings</div>
            <p className="mt-0.5 text-[10px] leading-relaxed text-ide-muted">
              Only active rows with a stable ConnectorInstance identity can be selected. Secrets and account lifecycle stay outside the Profile.
            </p>
          </div>
        </div>

        {connectionIds.length === 0 ? (
          <div className="mt-3 rounded-lg border border-dashed border-ide-border/60 px-3 py-3 text-[10px] text-ide-muted">
            No active external ConnectorInstance is available for AI-specific binding.
          </div>
        ) : (
          <div className="mt-3 space-y-2">
            {connectionIds.map((connectorId) => {
              const options = optionsByConnector.get(connectorId) || []
              const bound = boundByConnector.get(connectorId)
              const selected = selectedInstances[connectorId] || bound?.connector_instance_id || options[0]?.connectorInstanceId || ''
              const busy = pendingAction === `bind:${connectorId}` || pendingAction === `remove:${connectorId}`
              return (
                <div key={connectorId} className="rounded-lg border border-ide-border/50 bg-ide-panel/50 p-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="truncate text-xs font-medium text-ide-text">{options[0]?.displayName || connectorId}</div>
                      <div className="truncate font-mono text-[9px] text-ide-muted">{connectorId}</div>
                    </div>
                    {bound && (
                      <span className="inline-flex items-center gap-1 rounded-full border border-[var(--status-success-border)] bg-[var(--status-success-surface)] px-2 py-0.5 text-[9px] text-[var(--status-success-text)]">
                        <CheckCircle2 size={9} /> Bound
                      </span>
                    )}
                  </div>
                  <div className="mt-2 flex flex-col gap-2 sm:flex-row">
                    <select
                      value={selected}
                      onChange={(event) => setSelectedInstances((current) => ({ ...current, [connectorId]: event.target.value }))}
                      disabled={options.length === 0 || busy}
                      className="min-w-0 flex-1 rounded-lg border border-ide-border bg-ide-control-bg px-2 py-1.5 text-[10px] text-ide-text disabled:opacity-50"
                    >
                      {options.length === 0 && <option value={bound?.connector_instance_id || ''}>Bound instance is not currently active</option>}
                      {options.map((option) => (
                        <option key={option.connectorInstanceId} value={option.connectorInstanceId}>
                          {option.displayName} · {option.status} · {option.connectorInstanceId.slice(0, 8)}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={() => void handleBindConnection(connectorId)}
                      disabled={!selected || options.length === 0 || busy}
                      className="inline-flex items-center justify-center gap-1 rounded-lg border border-ide-accent/40 px-2.5 py-1.5 text-[10px] text-ide-accent disabled:opacity-50"
                    >
                      {pendingAction === `bind:${connectorId}` ? <Loader2 size={11} className="animate-spin" /> : <Link2 size={11} />}
                      {bound ? 'Update' : 'Bind'}
                    </button>
                    {bound && (
                      <button
                        type="button"
                        onClick={() => void handleRemoveConnection(connectorId)}
                        disabled={busy}
                        className="inline-flex items-center justify-center gap-1 rounded-lg border border-ide-border/60 px-2.5 py-1.5 text-[10px] text-ide-muted hover:text-ide-text disabled:opacity-50"
                      >
                        <Unlink size={11} /> Remove
                      </button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>

      <ConnectorProfileEffectivePreviewPanel
        preview={preview}
        loading={previewLoading}
        error={null}
        onRefresh={() => void refreshPreview()}
        compact
      />
    </section>
  )
}
