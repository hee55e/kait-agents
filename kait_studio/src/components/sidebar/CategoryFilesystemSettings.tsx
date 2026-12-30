import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { FolderPlus, Loader2 } from 'lucide-react'
import { Modal, ModalBody, ModalFooter } from '../ui/Modal'
import { useTranslation } from '../../locales'
import { formatIntelligenceCategoryLabel } from '../../api/intelligenceTaxonomy.contract'
import type { CategoryFilesystemScope, CategoryProjectConfig, ProjectShellExecution, ProjectShellNetwork } from '../../api/categoryFilesystemApi'
import apiClient from '../../api/client'
import { areChatPayloadsEqual } from '../../utils/chatComparablePayload'
import { type FilesystemPolicyValue, toFilesystemDangerousActionsState } from '../connectors/shared/filesystemConfigContract'

const FolderTreeBrowser = lazy(() => import('../context_filters/widgets/FolderTreeBrowser'))
const clone = (value: CategoryProjectConfig): CategoryProjectConfig => ({ ...value, allowed_paths: [...value.allowed_paths], dangerous_actions: { ...value.dangerous_actions } })

export default function CategoryFilesystemSettings({ category, onClose }: { category: string; onClose: () => void }) {
  const { t } = useTranslation()
  const [loaded, setLoaded] = useState<CategoryFilesystemScope | null>(null)
  const [independent, setIndependent] = useState(false)
  const [draft, setDraft] = useState<CategoryProjectConfig | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [retry, setRetry] = useState(0)
  const [picker, setPicker] = useState(false)
  const [discard, setDiscard] = useState(false)
  const generation = useRef(0)
  const install = (data: CategoryFilesystemScope) => {
    setLoaded(data); setIndependent(data.independent)
    setDraft(clone(data.config ?? data.effective_config))
  }
  useEffect(() => {
    const id = ++generation.current
    setLoading(true); setSaving(false); setError(''); setLoaded(null); setDraft(null); setSaved(false); setPicker(false); setDiscard(false)
    apiClient.getCategoryFilesystemScope(category).then(data => {
      if (generation.current === id) install(data)
    }).catch((err: unknown) => {
      if (generation.current === id) setError(err instanceof Error ? err.message : String(err))
    }).finally(() => { if (generation.current === id) setLoading(false) })
    return () => { generation.current++ }
  }, [category, retry])
  const dirty = !!loaded && (independent !== loaded.independent || (independent && !areChatPayloadsEqual(draft, loaded.config)))
  const active = independent ? draft : loaded?.inherited_config
  const shellMode = (independent ? draft?.shell_execution : loaded?.inherited_shell_execution) ?? 'isolated'
  const shellNetwork = (independent ? draft?.shell_network : loaded?.inherited_shell_network) ?? 'none'
  const candidates = independent
    ? Array.from(new Set([...(loaded?.inherited_config.allowed_paths ?? []), ...(loaded?.config?.allowed_paths ?? []), ...(draft?.allowed_paths ?? [])]))
    : active?.allowed_paths ?? []
  const update = (patch: Partial<CategoryProjectConfig>) => {
    setDraft(current => current ? { ...current, ...patch } : current); setSaved(false); setDiscard(false)
  }
  const requestClose = () => { if (saving) return; if (dirty) setDiscard(true); else onClose() }
  const save = async () => {
    if (!loaded || !draft || saving || !dirty) return
    const id = generation.current
    setSaving(true); setError(''); setSaved(false)
    try {
      const data = await apiClient.saveCategoryFilesystemScope(category, { independent, config: independent ? clone(draft) : null })
      if (generation.current === id) { install(data); setSaved(true); setDiscard(false) }
    } catch (err) {
      if (generation.current === id) setError(err instanceof Error ? err.message : String(err))
    } finally { if (generation.current === id) setSaving(false) }
  }
  const actions = active ? toFilesystemDangerousActionsState(active.dangerous_actions) : null
  const source = loaded?.source_category ? formatIntelligenceCategoryLabel(loaded.source_category) : t('categoryFilesystem.global')

  const inheritedSource = loaded?.inherited_source_category !== undefined
    ? loaded.inherited_source_category ? formatIntelligenceCategoryLabel(loaded.inherited_source_category) : t('categoryFilesystem.global')
    : loaded && !loaded.independent ? source : null
  return (
    <Modal open title={t('categoryFilesystem.title')} onClose={requestClose} size="lg" closeOnOverlay={false} closeOnEsc={!saving}>
      <ModalBody className="space-y-4">
        <p className="text-xs text-ide-muted break-words">{formatIntelligenceCategoryLabel(category)}</p>
        {loading && <p role="status" className="flex items-center gap-2 text-sm text-ide-muted"><Loader2 size={16} className="animate-spin" />{t('categoryFilesystem.loading')}</p>}
        {error && <p role="alert" className="text-sm text-ide-error break-words">{t(loaded ? 'categoryFilesystem.saveFailed' : 'categoryFilesystem.loadFailed', { message: error })}</p>}
        {!loading && !loaded && <button type="button" className="btn-secondary" onClick={() => setRetry(value => value + 1)}>{t('categoryFilesystem.retry')}</button>}
        {!loading && loaded && active && (
          <>
            <fieldset disabled={saving} className="space-y-2">
              <legend className="sr-only">{t('categoryFilesystem.mode')}</legend>
              <label className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="category-filesystem-mode" checked={!independent} onChange={() => { setIndependent(false); setPicker(false); setSaved(false); setDiscard(false) }} />{t('categoryFilesystem.inherit')}</label>
              <label className="flex items-center gap-2 text-sm cursor-pointer"><input type="radio" name="category-filesystem-mode" checked={independent} onChange={() => {
                // Each OFF -> ON transition snapshots the current inherited effective policy.
                setDraft({ ...clone(loaded.inherited_config), unrestricted: false }); setIndependent(true); setSaved(false); setDiscard(false)
              }} />{t('categoryFilesystem.independent')}</label>
            </fieldset>
            <p className="text-xs text-ide-muted" role="status">{dirty ? t('categoryFilesystem.dirty') : loaded.independent ? t('categoryFilesystem.ownSaved') : t('categoryFilesystem.inheritedFrom', { source })}</p>

            {dirty && <p className="text-xs text-ide-muted">{independent ? t('categoryFilesystem.draftSource', { source: formatIntelligenceCategoryLabel(category) }) : inheritedSource ? t('categoryFilesystem.inheritedFrom', { source: inheritedSource }) : t('categoryFilesystem.parentPreview')}</p>}
            {independent && <p className="text-xs text-ide-muted">{t('categoryFilesystem.snapshotHint')}</p>}
            <fieldset disabled={!independent || saving} className="space-y-3">
              <legend className="text-sm font-medium text-ide-text mb-2">{t('categoryFilesystem.repositories')}</legend>
              {!independent && active.unrestricted && <p className="text-sm text-ide-muted">{t('categoryFilesystem.unrestricted')}</p>}
              {candidates.length > 0 && <div className="max-h-44 overflow-y-auto divide-y divide-ide-border/40">
                {candidates.map(path => <label key={path} className="flex items-start gap-2 py-2 text-xs"><input className="mt-0.5 shrink-0" type="checkbox" aria-label={path} checked={active.allowed_paths.includes(path)} onChange={event => update({ allowed_paths: event.target.checked ? [...active.allowed_paths, path] : active.allowed_paths.filter(value => value !== path) })} /><span className="break-all font-mono">{path}</span></label>)}
              </div>}
              {!active.unrestricted && active.allowed_paths.length === 0 && <p className="text-sm font-medium text-ide-warning">{t('categoryFilesystem.empty')}</p>}
              {independent && <button type="button" onClick={() => setPicker(value => !value)} aria-expanded={picker} className="btn-secondary inline-flex items-center gap-2 text-xs"><FolderPlus size={14} />{t('categoryFilesystem.addRoot')}</button>}
              {picker && independent && <div className="max-h-64 overflow-auto"><Suspense fallback={<p role="status">{t('categoryFilesystem.loading')}</p>}><FolderTreeBrowser mode="folder" multiple={false} value="" onChange={value => {
                const path = typeof value === 'string' ? value : Array.isArray(value) ? value[0] : null
                if (!path) return
                update({ allowed_paths: Array.from(new Set([...active.allowed_paths, path])) }); setPicker(false)
              }} /></Suspense></div>}
              <label className="flex items-center justify-between gap-3 text-sm border-t border-ide-border/50 pt-3"><span>{t('filesystemConnector.sections.readOnly.title')}</span><input type="checkbox" checked={active.read_only} onChange={event => update({ read_only: event.target.checked })} /></label>
              {actions && <div className="space-y-2">{(['delete', 'rmtree', 'overwrite'] as const).map(action => <label key={action} className="flex items-center justify-between gap-3 text-xs"><span>{t(`filesystemConnector.dangerousActions.${action}.label`)}</span><select className="settings-select !w-28" value={actions[action]} onChange={event => update({ dangerous_actions: { ...active.dangerous_actions, [action]: event.target.value as FilesystemPolicyValue } })}>{(['allow', 'ask', 'deny'] as const).map(policy => <option key={policy} value={policy}>{t(`filesystemConnector.policy.${policy}`)}</option>)}</select></label>)}</div>}
            </fieldset>
            {independent && !dirty && !areChatPayloadsEqual(loaded.config && { ...loaded.config, shell_execution: undefined, shell_network: undefined }, { ...loaded.effective_config, shell_execution: undefined, shell_network: undefined }) && <div className="text-xs text-ide-muted space-y-1"><p>{t('categoryFilesystem.ceiling')}</p><p className="font-mono break-all">{loaded.effective_config.allowed_paths.length ? loaded.effective_config.allowed_paths.join(' · ') : t('categoryFilesystem.empty')}</p></div>}
            <label className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <span>{t('categoryFilesystem.shellMode')}</span>
              <select className="settings-select" disabled={!independent || saving} value={shellMode} onChange={event => update({ shell_execution: event.target.value as ProjectShellExecution })}>
                <option value="isolated">{t('categoryFilesystem.shellIsolated')}</option>
                <option value="local_workspace">{t('categoryFilesystem.shellLocal')}</option>
              </select>
            </label>
            {shellMode === 'isolated' ? (
              <>
                <label className="flex flex-wrap items-center justify-between gap-2 text-sm">
                  <span>{t('categoryFilesystem.shellNetwork')}</span>
                  <select className="settings-select" disabled={!independent || saving} value={shellNetwork} onChange={event => update({ shell_network: event.target.value as ProjectShellNetwork })}>
                    <option value="none">{t('categoryFilesystem.networkNone')}</option>
                    <option value="bridge">{t('categoryFilesystem.networkBridge')}</option>
                  </select>
                </label>
                <p className="text-xs text-ide-muted">{t('categoryFilesystem.networkBoundary')}</p>
              </>
            ) : <p className="text-xs text-ide-muted">{t('categoryFilesystem.shellBoundary')}</p>}
            <p className="text-xs text-ide-muted border-t border-ide-border/50 pt-3">{t('categoryFilesystem.executionHint')}</p>
            {saved && <p role="status" className="text-sm text-ide-accent">{t('categoryFilesystem.saved')}</p>}
          </>
        )}
        {discard && <div role="alert" className="flex flex-wrap items-center justify-between gap-2 text-sm"><span>{t('categoryFilesystem.discardHint')}</span><button type="button" className="btn-secondary" onClick={onClose}>{t('categoryFilesystem.discard')}</button></div>}
      </ModalBody>
      <ModalFooter>
        <button type="button" className="btn-secondary" disabled={saving} onClick={requestClose}>{t('categoryFilesystem.close')}</button>
        {loaded && <button type="button" className="btn-primary" disabled={!dirty || saving || loading} onClick={() => void save()}>{t(saving ? 'categoryFilesystem.saving' : 'categoryFilesystem.save')}</button>}
      </ModalFooter>
    </Modal>
  )
}
