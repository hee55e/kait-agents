import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Braces,
  Download,
  FileUp,
  History,
  Loader2,
  Pencil,
  Plus,
  Save,
  Trash2,
} from 'lucide-react'

import apiClient from '../../api/client'
import type {
  ConnectorProfileDetail,
  ConnectorProfileEntries,
  ConnectorProfilePortablePayload,
  ConnectorProfileSummary,
} from '../../api/connectorProfiles.contract'
import ConnectorProfileEntriesEditor from './ConnectorProfileEntriesEditor'
import { getConnectorApiErrorMessage } from './shared/apiError'
import {
  CONNECTOR_PROFILE_ADAPTERS,
  countConnectorProfileDomains,
  validateConnectorProfileEntries,
} from './shared/connectorProfileRegistry'

const DEFAULT_CONNECTOR_ID = CONNECTOR_PROFILE_ADAPTERS[0]?.connectorId || ''

function downloadPortableProfile(payload: ConnectorProfilePortablePayload): void {
  const safeName = payload.profile.name.trim().replace(/[^a-z0-9._-]+/gi, '-').replace(/^-+|-+$/g, '') || 'connector-profile'
  const blob = new Blob([`${JSON.stringify(payload, null, 2)}\n`], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${safeName}.connector-profile.json`
  anchor.click()
  URL.revokeObjectURL(url)
}

function firstConnectorId(entries: ConnectorProfileEntries): string {
  return Object.keys(entries)[0] || DEFAULT_CONNECTOR_ID
}

export default function ConnectorProfilesPanel() {
  const [profiles, setProfiles] = useState<ConnectorProfileSummary[]>([])
  const [selectedProfileId, setSelectedProfileId] = useState<string | null>(null)
  const [detail, setDetail] = useState<ConnectorProfileDetail | null>(null)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [entries, setEntries] = useState<ConnectorProfileEntries>({})
  const [selectedConnectorId, setSelectedConnectorId] = useState(DEFAULT_CONNECTOR_ID)
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const importInputRef = useRef<HTMLInputElement | null>(null)

  const applyEntries = useCallback((candidate: unknown) => {
    const validated = validateConnectorProfileEntries(candidate)
    setEntries(validated)
    setSelectedConnectorId((current) => (
      current && validated[current]
        ? current
        : firstConnectorId(validated)
    ))
  }, [])

  const loadProfiles = useCallback(async (preferredProfileId?: string | null) => {
    setLoading(true)
    setError(null)
    try {
      const response = await apiClient.listConnectorProfiles()
      setProfiles(response.profiles)
      setSelectedProfileId((current) => {
        const target = preferredProfileId || current
        if (target && response.profiles.some((profile) => profile.profile_id === target)) return target
        return response.profiles[0]?.profile_id || null
      })
    } catch (loadError) {
      setError(getConnectorApiErrorMessage(loadError, 'Failed to load Connector Profiles.'))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadProfiles()
  }, [loadProfiles])

  useEffect(() => {
    if (!selectedProfileId) {
      setDetail(null)
      setName('')
      setDescription('')
      setEntries({})
      setSelectedConnectorId(DEFAULT_CONNECTOR_ID)
      return
    }
    let cancelled = false
    setDetailLoading(true)
    setError(null)
    apiClient.getConnectorProfile(selectedProfileId)
      .then((nextDetail) => {
        if (cancelled) return
        const latestEntries = validateConnectorProfileEntries(nextDetail.revisions[0]?.entries || {})
        setDetail(nextDetail)
        setName(nextDetail.name)
        setDescription(nextDetail.description || '')
        setEntries(latestEntries)
        setSelectedConnectorId(firstConnectorId(latestEntries))
      })
      .catch((loadError) => {
        if (!cancelled) setError(getConnectorApiErrorMessage(loadError, 'Failed to load Connector Profile.'))
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [selectedProfileId])

  const startNewProfile = () => {
    setSelectedProfileId(null)
    setDetail(null)
    setName('')
    setDescription('')
    setEntries({})
    setSelectedConnectorId(DEFAULT_CONNECTOR_ID)
    setError(null)
    setNotice(null)
  }

  const handleSave = async () => {
    const trimmedName = name.trim()
    if (!trimmedName || busy) return
    setBusy(selectedProfileId ? 'revision' : 'create')
    setError(null)
    setNotice(null)
    try {
      const validatedEntries = validateConnectorProfileEntries(entries)
      if (!selectedProfileId) {
        const created = await apiClient.createConnectorProfile({
          name: trimmedName,
          description: description.trim() || null,
          entries: validatedEntries,
        })
        setNotice('Connector Profile created with immutable revision 1.')
        await loadProfiles(created.profile.profile_id)
      } else {
        const metadataChanged = name !== detail?.name || description !== (detail?.description || '')
        if (metadataChanged) {
          await apiClient.updateConnectorProfileMetadata(selectedProfileId, {
            name: trimmedName,
            description: description.trim() || null,
          })
        }
        const revision = await apiClient.createConnectorProfileRevision(selectedProfileId, {
          entries: validatedEntries,
        })
        setNotice(`Created immutable revision ${revision.revision_number}.`)
        await loadProfiles(selectedProfileId)
        const nextDetail = await apiClient.getConnectorProfile(selectedProfileId)
        const latestEntries = validateConnectorProfileEntries(nextDetail.revisions[0]?.entries || {})
        setDetail(nextDetail)
        setName(nextDetail.name)
        setDescription(nextDetail.description || '')
        setEntries(latestEntries)
        setSelectedConnectorId(firstConnectorId(latestEntries))
      }
    } catch (saveError) {
      setError(getConnectorApiErrorMessage(saveError, 'Failed to save Connector Profile.'))
    } finally {
      setBusy(null)
    }
  }

  const handleRenameMetadata = async () => {
    if (!selectedProfileId || !name.trim() || busy) return
    setBusy('metadata')
    setError(null)
    setNotice(null)
    try {
      await apiClient.updateConnectorProfileMetadata(selectedProfileId, {
        name: name.trim(),
        description: description.trim() || null,
      })
      setNotice('Profile metadata updated. Revision content was not changed.')
      await loadProfiles(selectedProfileId)
      setDetail(await apiClient.getConnectorProfile(selectedProfileId))
    } catch (saveError) {
      setError(getConnectorApiErrorMessage(saveError, 'Failed to update Connector Profile metadata.'))
    } finally {
      setBusy(null)
    }
  }

  const handleDelete = async () => {
    if (!selectedProfileId || busy) return
    const confirmed = typeof window === 'undefined' || window.confirm(
      `Delete Connector Profile "${detail?.name || selectedProfileId}"? Profiles in use cannot be deleted.`,
    )
    if (!confirmed) return
    setBusy('delete')
    setError(null)
    try {
      await apiClient.deleteConnectorProfile(selectedProfileId)
      setNotice('Connector Profile deleted.')
      setSelectedProfileId(null)
      await loadProfiles(null)
    } catch (deleteError) {
      setError(getConnectorApiErrorMessage(deleteError, 'Failed to delete Connector Profile.'))
    } finally {
      setBusy(null)
    }
  }

  const handleExport = async (revisionId?: string | null) => {
    if (!selectedProfileId || busy) return
    setBusy(revisionId ? `export:${revisionId}` : 'export')
    setError(null)
    try {
      downloadPortableProfile(await apiClient.exportConnectorProfile(selectedProfileId, revisionId))
      setNotice(revisionId
        ? 'Exported the selected immutable revision as a portable secret-free payload.'
        : 'Exported the latest portable secret-free Profile payload. Local IDs and Connection bindings were not included.')
    } catch (exportError) {
      setError(getConnectorApiErrorMessage(exportError, 'Failed to export Connector Profile.'))
    } finally {
      setBusy(null)
    }
  }

  const handleImportFile = async (file: File) => {
    setBusy('import')
    setError(null)
    setNotice(null)
    try {
      const payload = JSON.parse(await file.text()) as ConnectorProfilePortablePayload
      const created = await apiClient.importConnectorProfile(payload)
      setNotice('Imported a new local Profile. User and ConnectorInstance identities were not transported.')
      await loadProfiles(created.profile.profile_id)
    } catch (importError) {
      setError(getConnectorApiErrorMessage(importError, 'Failed to import Connector Profile.'))
    } finally {
      setBusy(null)
      if (importInputRef.current) importInputRef.current.value = ''
    }
  }

  const loadRevisionIntoEditor = (candidate: unknown, revisionNumber: number) => {
    try {
      applyEntries(candidate)
      setNotice(`Loaded immutable revision ${revisionNumber} into the typed draft. Saving creates a new revision.`)
      setError(null)
    } catch (revisionError) {
      setError(getConnectorApiErrorMessage(revisionError, 'Failed to load revision into the typed editor.'))
    }
  }

  const entriesCount = Object.keys(entries).length
  const domainCount = countConnectorProfileDomains(entries)

  return (
    <div className="h-full min-h-0 overflow-y-auto p-4 sm:p-5" data-connector-profiles-panel>
      <div className="mx-auto grid max-w-6xl gap-4 lg:grid-cols-[260px_minmax(0,1fr)]">
        <aside className="space-y-3 rounded-2xl border border-ide-border/60 bg-ide-panel/50 p-3">
          <div className="flex items-start justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-ide-text">Setting Profiles</h3>
              <p className="mt-1 text-[10px] text-ide-muted">Reusable, secret-free Connector configuration bundles.</p>
            </div>
            <button type="button" onClick={startNewProfile} className="btn-icon" title="New Profile">
              <Plus size={15} />
            </button>
          </div>
          <div className="flex gap-2">
            <button type="button" onClick={() => importInputRef.current?.click()} disabled={Boolean(busy)} className="settings-action-btn flex flex-1 items-center justify-center gap-1 px-2 py-1.5 text-[10px]">
              <FileUp size={11} /> Import
            </button>
            <input
              ref={importInputRef}
              type="file"
              accept="application/json,.json"
              className="hidden"
              onChange={(event) => {
                const file = event.target.files?.[0]
                if (file) void handleImportFile(file)
              }}
            />
            <button type="button" onClick={() => void handleExport()} disabled={!selectedProfileId || Boolean(busy)} className="settings-action-btn flex flex-1 items-center justify-center gap-1 px-2 py-1.5 text-[10px] disabled:opacity-50">
              <Download size={11} /> Export
            </button>
          </div>

          {loading ? (
            <div className="flex items-center gap-2 py-3 text-xs text-ide-muted"><Loader2 size={13} className="animate-spin" /> Loading...</div>
          ) : profiles.length === 0 ? (
            <div className="rounded-xl border border-dashed border-ide-border/60 px-3 py-4 text-center text-xs text-ide-muted">No Profiles yet.</div>
          ) : (
            <div className="space-y-1.5">
              {profiles.map((profile) => (
                <button
                  key={profile.profile_id}
                  type="button"
                  onClick={() => setSelectedProfileId(profile.profile_id)}
                  className={`w-full rounded-xl border px-3 py-2 text-left transition-colors ${selectedProfileId === profile.profile_id ? 'border-ide-accent/60 bg-ide-accent/10' : 'border-ide-border/50 bg-ide-bg/40 hover:bg-ide-hover'}`}
                >
                  <span className="block truncate text-xs font-medium text-ide-text">{profile.name}</span>
                  <span className="mt-0.5 block truncate text-[9px] text-ide-muted">
                    revision {profile.latest_revision_number || 0} · {profile.latest_content_hash?.slice(0, 10) || 'empty'}
                  </span>
                </button>
              ))}
            </div>
          )}
        </aside>

        <section className="min-w-0 rounded-2xl border border-ide-border/60 bg-ide-panel/40 p-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div>
              <div className="flex items-center gap-2">
                <Braces size={16} className="text-ide-accent" />
                <h3 className="text-sm font-semibold text-ide-text">{selectedProfileId ? 'Profile revision editor' : 'New Setting Profile'}</h3>
              </div>
              <p className="mt-1 text-[10px] text-ide-muted">
                Revisions are immutable complete sparse layers. Credentials, accounts, Connection state, approvals, and force_* fields are rejected.
              </p>
            </div>
            {selectedProfileId && (
              <div className="flex gap-1.5">
                <button type="button" onClick={() => void handleRenameMetadata()} disabled={Boolean(busy)} className="settings-action-btn inline-flex items-center gap-1 px-2 py-1.5 text-[10px]"><Pencil size={11} /> Metadata</button>
                <button type="button" onClick={() => void handleDelete()} disabled={Boolean(busy)} className="inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-[10px] text-[var(--status-danger-text)] hover:bg-[var(--status-danger-surface)]"><Trash2 size={11} /> Delete</button>
              </div>
            )}
          </div>

          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            <label className="text-[10px] font-semibold uppercase tracking-wider text-ide-muted">
              Profile name
              <input value={name} maxLength={120} onChange={(event) => setName(event.target.value)} className="mt-1 w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-sm normal-case text-ide-text outline-none" />
            </label>
            <label className="text-[10px] font-semibold uppercase tracking-wider text-ide-muted">
              Description
              <input value={description} onChange={(event) => setDescription(event.target.value)} className="mt-1 w-full rounded-lg border border-ide-border bg-ide-control-bg px-3 py-2 text-sm normal-case text-ide-text outline-none" />
            </label>
          </div>

          <ConnectorProfileEntriesEditor
            entries={entries}
            selectedConnectorId={selectedConnectorId}
            disabled={Boolean(busy) || detailLoading}
            onEntriesChange={setEntries}
            onSelectedConnectorIdChange={setSelectedConnectorId}
          />
          <div className="mt-2 text-[10px] text-[var(--status-success-text)]">
            {entriesCount} Connectors · {domainCount} authored domains · typed secret-free V1 shape
          </div>

          {error && <div className="mt-3 rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-3 py-2 text-xs text-[var(--status-danger-text)]">{error}</div>}
          {notice && <div className="mt-3 rounded-lg border border-[var(--status-success-border)] bg-[var(--status-success-surface)] px-3 py-2 text-xs text-[var(--status-success-text)]">{notice}</div>}

          <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
            <div className="text-[10px] text-ide-muted">
              {detailLoading ? 'Loading immutable history...' : detail ? `${detail.revisions.length} immutable revisions` : 'A new Profile starts at revision 1.'}
            </div>
            <button type="button" onClick={() => void handleSave()} disabled={!name.trim() || Boolean(busy)} className="settings-action-btn settings-action-btn--accent inline-flex items-center gap-2 px-3 py-2 text-xs font-semibold disabled:opacity-50">
              {busy === 'create' || busy === 'revision' ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
              {selectedProfileId ? 'Create immutable revision' : 'Create Profile'}
            </button>
          </div>

          {detail && detail.revisions.length > 0 && (
            <details className="mt-4 rounded-xl border border-ide-border/60 bg-ide-bg/40">
              <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-xs font-medium text-ide-text"><History size={13} /> Revision history</summary>
              <div className="space-y-1.5 border-t border-ide-border/40 p-3">
                {detail.revisions.map((revision) => (
                  <div
                    key={revision.revision_id}
                    className="flex items-center gap-1.5 rounded-lg border border-ide-border/40 px-2 py-1.5 hover:bg-ide-hover"
                  >
                    <button
                      type="button"
                      aria-label={`Load revision ${revision.revision_number}`}
                      onClick={() => loadRevisionIntoEditor(revision.entries, revision.revision_number)}
                      className="flex min-w-0 flex-1 items-center justify-between gap-3 px-1 py-0.5 text-left"
                    >
                      <span className="text-xs text-ide-text">Revision {revision.revision_number}</span>
                      <span className="truncate font-mono text-[9px] text-ide-muted">{revision.content_hash}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleExport(revision.revision_id)}
                      disabled={Boolean(busy)}
                      className="btn-icon shrink-0 disabled:opacity-40"
                      title={`Export revision ${revision.revision_number}`}
                      aria-label={`Export revision ${revision.revision_number}`}
                    >
                      {busy === `export:${revision.revision_id}` ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />}
                    </button>
                  </div>
                ))}
              </div>
            </details>
          )}
        </section>
      </div>
    </div>
  )
}
