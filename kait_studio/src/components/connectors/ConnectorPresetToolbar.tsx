import { useEffect, useRef, useState } from 'react'
import { useTranslation } from '../../locales'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { previewPresetSnapshot, sanitizePresetSnapshot, type ConnectorPresetSnapshot, type ConnectorPresetMode } from './shared/connectorPresetDraft'

export interface ConnectorPresetRecord {
  preset_id: string
  name: string
  description?: string | null
  snapshot: ConnectorPresetSnapshot
  is_default: boolean
  exclusions?: string[]
  warnings?: string[]
}
export interface ConnectorPresetRepository {
  list: () => Promise<ConnectorPresetRecord[]>
  create: (value: { name: string; description: string; snapshot: ConnectorPresetSnapshot }) => Promise<ConnectorPresetRecord>
  update: (id: string, value: { name?: string; description?: string; snapshot?: ConnectorPresetSnapshot; is_default?: boolean }) => Promise<ConnectorPresetRecord>
  remove: (id: string) => Promise<void>
  preview?: (id: string, draft: ConnectorPresetSnapshot, mode: ConnectorPresetMode) => Promise<{ snapshot: ConnectorPresetSnapshot; exclusions: string[]; warnings: string[] }>
}
interface Props {
  repository: ConnectorPresetRepository
  draft: ConnectorPresetSnapshot
  exposureStaged?: boolean
  onChange: (draft: ConnectorPresetSnapshot, exposureStaged: boolean) => void
  catalog: { tools: readonly string[]; connectors: readonly string[] }
  disabled?: boolean
  captureDraft?: () => Promise<ConnectorPresetSnapshot>
}

/** No Processor/override write lives here. Apply and undo only publish an immutable draft. */
export default function ConnectorPresetToolbar({ repository, draft, exposureStaged = false, onChange, catalog, disabled = false, captureDraft }: Props) {
  const { t } = useTranslation()
  const [presets, setPresets] = useState<ConnectorPresetRecord[]>([])
  const [selected, setSelected] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [editing, setEditing] = useState(false)
  const [mode, setMode] = useState<ConnectorPresetMode>('replace')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [preview, setPreview] = useState<ReturnType<typeof previewPresetSnapshot> | null>(null)
  const [undo, setUndo] = useState<{ draft: ConnectorPresetSnapshot; exposureStaged: boolean } | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [deleteConfirm, setDeleteConfirm] = useState(false)
  const generation = useRef(0)

  const inputs = useRef({ draft, catalog })
  inputs.current = { draft, catalog }
  useEffect(() => {
    const request = ++generation.current
    setLoading(true)
    repository.list().then(rows => { if (generation.current === request) setPresets(rows) })
      .catch(e => { if (generation.current === request) setError(getConnectorApiErrorMessage(e, t('connectors.presets.loadError'))) })
      .finally(() => { if (generation.current === request) setLoading(false) })
    return () => { generation.current++ }
  }, [repository, t])
  // Any manual draft change makes an already-presented diff stale. Undo is an explicit whole-draft rollback.
  useEffect(() => { setPreview(null) }, [draft, catalog])
  const preset = presets.find(x => x.preset_id === selected)
  const locked = disabled || loading || busy
  const select = (id: string) => {
    setSelected(id); setPreview(null); setDeleteConfirm(false); setError(null)
    const row = presets.find(x => x.preset_id === id)
    setName(row?.name || ''); setDescription(row?.description || ''); setEditing(false)
  }
  const mutate = async (operation: () => Promise<void>) => {
    const request = generation.current
    setBusy(true); setError(null)
    try { await operation() } catch (e) { if (request === generation.current) setError(getConnectorApiErrorMessage(e, t('connectors.presets.saveError'))) }
    finally { if (request === generation.current) setBusy(false) }
  }
  const showPreview = (nextMode = mode) => void mutate(async () => {
    if (!preset) return
    const request = generation.current
    const canonical = repository.preview ? await repository.preview(preset.preset_id, draft, nextMode) : null
    if (request !== generation.current || inputs.current.draft !== draft || inputs.current.catalog !== catalog) return
    const diff = previewPresetSnapshot(draft, canonical?.snapshot || preset.snapshot, canonical ? 'replace' : nextMode, catalog)
    if (!preset.snapshot.tool_exposure_policy) {
      // The API may carry forward target exposure for a legacy snapshot; keep the
      // untouched local policy, including preferences for currently unbound tools.
      if (draft.tool_exposure_policy) diff.draft.tool_exposure_policy = draft.tool_exposure_policy
      else delete diff.draft.tool_exposure_policy
      diff.exposureChanged = false
    }
    setPreview({ ...diff,
      excluded: [...new Set([...diff.excluded, ...(preset.exclusions || []), ...(canonical?.exclusions || [])])],
      missing: { ...diff.missing, tools: [...new Set([...diff.missing.tools, ...(preset.warnings || []), ...(canonical?.warnings || [])])] },
    })
    setEditing(false)
  })
  const save = (overwrite: boolean) => void mutate(async () => {
    const request = generation.current
    const captured = captureDraft ? await captureDraft() : draft
    if (request !== generation.current || inputs.current.draft !== draft) return
    const safe = sanitizePresetSnapshot(captured)
    const value = { name: name.trim(), description: description.trim(), snapshot: safe.snapshot }
    const row = overwrite && preset ? await repository.update(preset.preset_id, value) : await repository.create(value)
    if (request !== generation.current) return
    setPresets(rows => [...rows.filter(x => x.preset_id !== row.preset_id), row])
    setSelected(row.preset_id); setEditing(false)
    const excluded = [...safe.excluded, ...(row.exclusions || [])]
    setNotice(`${t('connectors.presets.saved')} ${excluded.length ? `${t('connectors.presets.excluded')}: ${excluded.join(', ')}` : ''} ${(row.warnings || []).join(', ')}`)
  })
  const button = 'rounded border border-ide-border px-2 py-1 text-xs disabled:opacity-40 hover:bg-ide-hover'
  return <section aria-label={t('connectors.presets.title')} className="min-w-0 text-ide-text" data-connector-preset-toolbar>
    <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={t('connectors.presets.title')}>
      <select aria-label={t('connectors.presets.choose')} value={selected} onChange={e => select(e.target.value)} disabled={locked} className={`${button} min-w-0 max-w-56 bg-ide-control-bg`}>
        <option value="">{loading ? t('connectors.presets.loading') : t('connectors.presets.choose')}</option>
        {presets.map(row => <option key={row.preset_id} value={row.preset_id}>{row.is_default ? '★ ' : ''}{row.name}</option>)}
      </select>
      <button type="button" className={button} disabled={!preset || locked} onClick={() => showPreview()}>{t('connectors.presets.preview')}</button>
      <button type="button" className={button} disabled={locked} aria-expanded={editing} onClick={() => { setEditing(!editing); setPreview(null) }}>{t('connectors.presets.saveDraft')}</button>
      <button type="button" className={button} disabled={!undo || locked} onClick={() => { if (undo) onChange(structuredClone(undo.draft), undo.exposureStaged); setUndo(null); setNotice(t('connectors.presets.undone')) }}>{t('connectors.presets.undo')}</button>
    </div>
    {editing && <div className="mt-2 space-y-2 rounded border border-ide-border p-2">
      <label className="block text-xs">{t('connectors.presets.name')}<input value={name} maxLength={120} onChange={e => setName(e.target.value)} disabled={busy} className="ml-2 rounded border border-ide-border bg-ide-control-bg px-2 py-1" /></label>
      <label className="block text-xs">{t('connectors.presets.description')}<input value={description} maxLength={2000} onChange={e => setDescription(e.target.value)} disabled={busy} className="ml-2 rounded border border-ide-border bg-ide-control-bg px-2 py-1" /></label>
      <p className="text-xs text-ide-muted">{t('connectors.presets.safety')}</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={button} disabled={!name.trim() || locked} onClick={() => save(false)}>{t('connectors.presets.create')}</button>
        <button type="button" className={button} disabled={!preset || !name.trim() || locked} onClick={() => save(true)}>{t('connectors.presets.update')}</button>
        <button type="button" className={button} disabled={!preset || locked} onClick={() => void mutate(async () => { const row = await repository.update(preset!.preset_id, { is_default: !preset!.is_default }); setPresets(rows => rows.map(x => x.preset_id === row.preset_id ? row : { ...x, is_default: row.is_default ? false : x.is_default })) })}>{preset?.is_default ? t('connectors.presets.clearDefault') : t('connectors.presets.setDefault')}</button>
        <button type="button" className={button} disabled={!preset || locked} onClick={() => setDeleteConfirm(true)}>{t('connectors.presets.delete')}</button>
        {deleteConfirm && <span role="group" aria-label={t('connectors.presets.confirmDelete')}><span className="mr-2 text-xs">{t('connectors.presets.confirmDelete')}</span><button type="button" className={button} disabled={locked} onClick={() => void mutate(async () => { await repository.remove(preset!.preset_id); setPresets(rows => rows.filter(x => x.preset_id !== preset!.preset_id)); select('') })}>{t('connectors.presets.confirm')}</button><button type="button" className={button} onClick={() => setDeleteConfirm(false)}>{t('common.cancel')}</button></span>}
      </div>
    </div>}
    {preview && <div className="mt-2 space-y-1 rounded border border-ide-border p-2 text-xs">
      <label>{t('connectors.presets.mode')} <select aria-label={t('connectors.presets.mode')} value={mode} onChange={e => { const next = e.target.value as ConnectorPresetMode; setMode(next); showPreview(next) }} className="rounded border border-ide-border bg-ide-control-bg px-2 py-1"><option value="replace">{t('connectors.presets.replace')}</option><option value="merge">{t('connectors.presets.merge')}</option></select></label>
      <p>{t('connectors.presets.additions')}: {preview.additions.join(', ') || '—'}</p>
      <p>{t('connectors.presets.removals')}: {preview.removals.join(', ') || '—'}</p>
      <p>{t('connectors.presets.settings')}: {[...preview.settingsChanges, ...(preview.exposureChanged ? [t('connectors.presets.exposure')] : [])].join(', ') || '—'}</p>
      <p>{t('connectors.presets.missing')}: {[...preview.missing.tools, ...preview.missing.connectors].join(', ') || '—'}</p>
      <p>{t('connectors.presets.excluded')}: {preview.excluded.join(', ') || '—'}</p>
      {!preset?.snapshot.tool_exposure_policy && <p className="text-ide-muted">{t('connectors.presets.legacyExposure')}</p>}
      <p className="text-ide-muted">{t('connectors.presets.draftOnly')}</p>
      <button type="button" className={button} disabled={locked} onClick={() => { setUndo({ draft: structuredClone(draft), exposureStaged }); onChange(structuredClone(preview.draft), exposureStaged || Boolean(preset?.snapshot.tool_exposure_policy && preview.draft.tool_exposure_policy)); setNotice(preview.missing.tools.length || preview.missing.connectors.length ? t('connectors.presets.partial') : t('connectors.presets.applied')); setPreview(null) }}>{t('connectors.presets.apply')}</button>
    </div>}
    {error && <p role="alert" className="mt-1 text-xs text-[var(--status-danger-text)]">{error}</p>}
    {notice && <p role="status" className="mt-1 text-xs text-ide-muted">{notice}</p>}
  </section>
}
