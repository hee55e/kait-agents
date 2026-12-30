import { forwardRef, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { ArrowDown, ArrowUp, Eye, Image as ImageIcon, MoreHorizontal, Plus, Star } from 'lucide-react'
import useTranslation from '../../locales'
import { ConfirmModal, useConfirm } from '../ui'
import { portfolioApi, PortfolioApiError, type PortfolioApi } from '../../api/portfolioApi'
import { PortfolioCover } from './PortfolioMedia'
import PortfolioPublicPreview from './PortfolioPublicPreview'
import PortfolioWorkEditor from './PortfolioWorkEditor'
import { createPortfolioWork, emptyPortfolio, movePortfolioWork, normalizePortfolioFeature, previewPortfolioOwnerDraft, validatePortfolio, type PortfolioCollection, type PortfolioWork, type PublicPortfolio } from './portfolioModel'
import './portfolio.css'
export interface PortfolioPanelHandle { save: () => Promise<boolean>; discard: () => void }
export interface PortfolioPanelState { dirty: boolean; saving: boolean; ready: boolean }
interface Props { aiInstanceId: string; name: string; description: string; profileImage?: string | null; savedIdentity?: { name: string; description: string; profileImage: string | null }; ownedAIs: { id: string; name: string }[]; onStateChange: (state: PortfolioPanelState) => void; api?: PortfolioApi }
const PortfolioPanel = forwardRef<PortfolioPanelHandle, Props>(function PortfolioPanel({ aiInstanceId, name, description, profileImage, savedIdentity, ownedAIs, onStateChange, api = portfolioApi }, ref) {
  const { t } = useTranslation()
  const [saved, setSaved] = useState<PortfolioCollection | null>(null)
  const [draft, setDraft] = useState<PortfolioCollection>(emptyPortfolio)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [conflict, setConflict] = useState(false)
  const [filter, setFilter] = useState('')
  const [editing, setEditing] = useState<PortfolioWork | null>(null)
  const [showPreview, setShowPreview] = useState(false)
  const [previewMode, setPreviewMode] = useState<'draft' | 'saved'>('draft')
  const [publicSaved, setPublicSaved] = useState<PublicPortfolio | null>(null)
  const [previewError, setPreviewError] = useState(false)
  const [confirm, modalProps] = useConfirm()
  const saveInFlight = useRef(false)
  const generation = useRef(0)
  const stagedAssets = useRef(new Set<string>())
  const alive = useRef(true)
  const trackedApi = useMemo<PortfolioApi>(() => ({ ...api, upload: async (id, file) => {
    const asset = await api.upload(id, file); if (alive.current) stagedAssets.current.add(asset.asset_id); else void api.deleteAsset(id, asset.asset_id).catch(() => {}); return asset
  } }), [api])
  const cleanStagedAssets = () => {
    for (const assetId of stagedAssets.current) void api.deleteAsset(aiInstanceId, assetId).catch(() => {})
    stagedAssets.current.clear()
  }
  useEffect(() => { alive.current = true; return () => { alive.current = false; cleanStagedAssets() } }, [aiInstanceId, api])
  const dirty = !!saved && JSON.stringify(draft) !== JSON.stringify(saved)
  const change = (value: PortfolioCollection) => { setDraft(normalizePortfolioFeature(value)); setError(null) }
  async function load(signal?: AbortSignal) {
    const current = ++generation.current
    setLoading(true); setError(null)
    try {
      const collection = await api.load(aiInstanceId, signal)
      if (current !== generation.current || signal?.aborted) return
      setSaved(collection); setDraft(structuredClone(collection)); setConflict(false)
      setPublicSaved(null)
    } catch (e) {
      if (current !== generation.current || signal?.aborted) return
      setError(t(e instanceof PortfolioApiError && e.status === 404 ? 'portfolio.notFound' : 'portfolio.loadError'))
    } finally { if (current === generation.current && !signal?.aborted) setLoading(false) }
  }
  useEffect(() => { const controller = new AbortController(); setSaved(null); setDraft(emptyPortfolio()); setFilter(''); setEditing(null); void load(controller.signal); return () => { controller.abort(); generation.current++ } }, [aiInstanceId, api])
  useEffect(() => onStateChange({ dirty: dirty || !!editing, saving, ready: !!saved && !loading && !editing && !conflict }), [dirty, editing, saving, saved, loading, onStateChange, conflict])
  useEffect(() => {
    if (!dirty) return
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', beforeUnload)
    return () => window.removeEventListener('beforeunload', beforeUnload)
  }, [dirty])
  const save = async () => {
    if (!saved || saveInFlight.current || saving || editing || conflict) return false
    const issue = validatePortfolio(draft)
    if (issue) { setError(t(`portfolio.${issue}`)); return false }
    saveInFlight.current = true
    const publishing = (draft.enabled && !saved.enabled) || draft.works.some(w => w.visibility === 'published' && JSON.stringify(w) !== JSON.stringify(saved.works.find(old => old.id === w.id)))
    if (publishing && !await confirm({ title: t('portfolio.publishTitle'), message: t('portfolio.publishBody'), confirmText: t('portfolio.publish'), cancelText: t('portfolio.keepEditing') })) { saveInFlight.current = false; return false }
    setSaving(true); setError(null)
    const current = generation.current
    try {
      const result = await api.save(aiInstanceId, structuredClone(draft), publishing)
      if (current !== generation.current) return false
      stagedAssets.current.clear(); setSaved(result); setDraft(structuredClone(result)); setConflict(false); setPublicSaved(null)
      return true
    } catch (e) {
      if (current !== generation.current) return false
      const stale = e instanceof PortfolioApiError && e.status === 409
      setConflict(stale); setError(t(e instanceof PortfolioApiError && e.code === 'COMMITTED_RELOAD_REQUIRED' ? 'portfolio.committedReload' : stale ? 'portfolio.conflict' : 'portfolio.saveError')); return false
    } finally { saveInFlight.current = false; if (current === generation.current) setSaving(false) }
  }
  useImperativeHandle(ref, () => ({ save, discard: () => { cleanStagedAssets(); if (saved) setDraft(structuredClone(saved)); setEditing(null); setError(null); setConflict(false) } }))
  const openSavedPreview = async () => {
    setPreviewMode('saved'); setPreviewError(false)
    const current = generation.current
    try { const preview = await api.preview(aiInstanceId); if (current === generation.current) setPublicSaved(preview) } catch { if (current === generation.current) setPreviewError(true) }
  }
  const applyWork = (work: PortfolioWork) => {
    const index = draft.works.findIndex(w => w.id === work.id)
    change({ ...draft, works: index < 0 ? [...draft.works, work] : draft.works.map(w => w.id === work.id ? work : w) })
    setEditing(null)
  }
  if (loading) return <div className="portfolio-loading" role="status"><span className="portfolio-skeleton" />{t('portfolio.loading')}</div>
  if (!saved) return <div className="portfolio-empty"><p role="alert">{error}</p><button type="button" onClick={() => void load()}>{t('portfolio.retry')}</button></div>
  const activeWorks = draft.works.filter(w => !w.archived)
  const visible = activeWorks.filter(w => !filter || w.category === filter)
  return <div className="portfolio-layout" aria-busy={saving}>
    <main className="portfolio-main" inert={saving}><header className="portfolio-heading"><div><h3>{t('portfolio.title')}</h3><p>{t('portfolio.intro')}</p></div><button className="portfolio-primary" type="button" disabled={saving || draft.works.length >= 200} onClick={() => setEditing(createPortfolioWork(draft.works.length))}><Plus size={16} />{t('portfolio.add')}</button></header>
      {error && <div role="alert" className="portfolio-error"><p>{error}</p>{conflict && <button type="button" onClick={async () => { if (await confirm({ title: t('portfolio.conflictConfirm'), confirmText: t('portfolio.loadLatest'), cancelText: t('portfolio.keepEditing') })) void load() }}>{t('portfolio.loadLatest')}</button>}</div>}
      <div className="portfolio-filter-row"><div className="portfolio-filters" aria-label={t('portfolio.category')}><button type="button" aria-pressed={!filter} onClick={() => setFilter('')}>{t('portfolio.all')} <span>{activeWorks.length}</span></button>{[...new Set(activeWorks.map(w => w.category).filter(Boolean))].map(category => <button type="button" key={category} aria-pressed={filter === category} onClick={() => setFilter(category)}>{category}</button>)}</div><button type="button" className="portfolio-mobile-preview" onClick={() => setShowPreview(!showPreview)}><Eye size={16} />{t(showPreview ? 'portfolio.hidePreview' : 'portfolio.showPreview')}</button></div>
      {!activeWorks.length ? <div className="portfolio-empty"><ImageIcon size={36} aria-hidden /><h4>{t('portfolio.emptyTitle')}</h4><p>{t('portfolio.emptyBody')}</p></div> : !visible.length ? <p>{t('portfolio.emptyFiltered')}</p> : <div className="portfolio-works-grid">{visible.map(work => {
        const index = activeWorks.findIndex(w => w.id === work.id)
        return <article key={work.id} className="portfolio-work"><div className="portfolio-work-media"><PortfolioCover url={work.cover_url} api={api} />{draft.featured_work_id === work.id && <span className="portfolio-featured"><Star size={12} />{t('portfolio.featured')}</span>}<details className="portfolio-work-menu"><summary aria-label={`${t('portfolio.edit')} ${work.title}`}><MoreHorizontal size={18} /></summary><div><button type="button" onClick={() => setEditing(work)}>{t('portfolio.edit')}</button><button type="button" disabled={work.visibility !== 'published'} onClick={() => change({ ...draft, featured_work_id: work.id })}>{t('portfolio.feature')}</button><button type="button" onClick={async () => { if (await confirm({ title: t('portfolio.deleteTitle'), message: t('portfolio.deleteBody'), confirmText: t('portfolio.remove'), cancelText: t('portfolio.cancel') })) change({ ...draft, works: work.revision === 0 ? draft.works.filter(w => w.id !== work.id) : draft.works.map(w => w.id === work.id ? { ...w, archived: true, visibility: 'private' as const } : w) }) }}>{t('portfolio.remove')}</button></div></details></div><div className="portfolio-work-caption"><button type="button" onClick={() => setEditing(work)} className="portfolio-work-name">{work.title}</button><span className="portfolio-visibility">{t(work.visibility === 'published' ? 'portfolio.public' : 'portfolio.private')}</span><p>{work.category}</p></div><div className="portfolio-order"><button type="button" disabled={!index || saving} aria-label={`${t('portfolio.moveUp')} ${work.title}`} onClick={() => change(movePortfolioWork(draft, work.id, -1))}><ArrowUp size={14} /></button><button type="button" disabled={index === activeWorks.length - 1 || saving} aria-label={`${t('portfolio.moveDown')} ${work.title}`} onClick={() => change(movePortfolioWork(draft, work.id, 1))}><ArrowDown size={14} /></button></div></article>
      })}<button type="button" className="portfolio-add-tile" disabled={draft.works.length >= 200} onClick={() => setEditing(createPortfolioWork(draft.works.length))}><Plus size={24} />{t('portfolio.add')}</button></div>}
      {draft.works.some(w => w.archived) && <details className="portfolio-archive"><summary>{t('portfolio.archived')} ({draft.works.filter(w => w.archived).length})</summary><p className="portfolio-hint">{t('portfolio.archiveHint')}</p>{draft.works.filter(w => w.archived).map(work => <div className="portfolio-archived-row" key={work.id}><span>{work.title}</span><button type="button" disabled={saving} onClick={() => change({ ...draft, works: draft.works.map(w => w.id === work.id ? { ...w, archived: false, visibility: 'private' as const } : w) })}>{t('portfolio.restore')}</button></div>)}</details>}
    </main>
    <aside inert={saving} className={`portfolio-preview-pane ${showPreview ? 'is-open' : ''}`}><header><h3><Eye size={16} />{t('portfolio.preview')}</h3><div className="portfolio-preview-tabs"><button type="button" aria-pressed={previewMode === 'draft'} onClick={() => setPreviewMode('draft')}>{t('portfolio.draftPreview')}</button><button type="button" aria-pressed={previewMode === 'saved'} onClick={() => void openSavedPreview()}>{t('portfolio.savedPreview')}</button></div></header><p className="portfolio-hint">{t(previewMode === 'draft' ? 'portfolio.previewHint' : 'portfolio.savedHint')}</p>
      {previewMode === 'draft' ? <PortfolioPublicPreview portfolio={previewPortfolioOwnerDraft(draft)} name={name} description={description} profileImage={profileImage} api={api} /> : previewError ? <p role="alert">{t('portfolio.previewError')}</p> : publicSaved ? <PortfolioPublicPreview portfolio={publicSaved} name={savedIdentity?.name || name} description={savedIdentity?.description ?? description} profileImage={savedIdentity?.profileImage ?? profileImage} api={api} /> : <p role="status">{t('portfolio.loading')}</p>}
      <section className="portfolio-exposure"><h4>{t('portfolio.exposure')}</h4><label><span>{t('portfolio.enable')}</span><input type="checkbox" role="switch" checked={draft.enabled} onChange={e => change({ ...draft, enabled: e.target.checked })} /></label><p className="portfolio-hint">{t('portfolio.enableHint')}</p><label>{t('portfolio.featured')}<select value={draft.featured_work_id || ''} onChange={e => change({ ...draft, featured_work_id: e.target.value || null })}><option value="">—</option>{activeWorks.filter(w => w.visibility === 'published').map(w => <option key={w.id} value={w.id}>{w.title}</option>)}</select></label></section>
    </aside>
    {editing && <PortfolioWorkEditor key={editing.id} aiInstanceId={aiInstanceId} work={editing} ownedAIs={ownedAIs} api={trackedApi} onApply={applyWork} onClose={async () => { if (await confirm({ title: t('portfolio.discardTitle'), message: t('portfolio.discardBody'), confirmText: t('portfolio.discard'), cancelText: t('portfolio.keepEditing') })) setEditing(null) }} />}
    <ConfirmModal {...modalProps} />
  </div>
})
export default PortfolioPanel
