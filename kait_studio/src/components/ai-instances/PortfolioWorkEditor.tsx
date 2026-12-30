import { createPortal } from 'react-dom'
import { useEffect, useRef, useState } from 'react'
import { X, Plus, Trash2 } from 'lucide-react'
import { PortfolioCover } from './PortfolioMedia'
import useTranslation from '../../locales'
import { useModalLifecycle } from '../ui/modalLifecycle'
import { portfolioApi, type PortfolioApi } from '../../api/portfolioApi'
import { safePortfolioUrl, type PortfolioWork } from './portfolioModel'
interface Props { aiInstanceId: string; work: PortfolioWork; ownedAIs: { id: string; name: string }[]; onApply: (work: PortfolioWork) => void; onClose: () => void; api?: PortfolioApi }
export default function PortfolioWorkEditor({ aiInstanceId, work, ownedAIs, onApply, onClose, api = portfolioApi }: Props) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState(() => structuredClone(work))
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const shell = useRef<HTMLDivElement>(null)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const patch = (values: Partial<PortfolioWork>) => { setError(null); setDraft(prev => ({ ...prev, ...values })) }
  useModalLifecycle({ open: true, containerRef: shell, onEscape: onClose, trapFocus: true })
  const apply = () => {
    if (!draft.title.trim()) return setError(t('portfolio.titleRequired'))
    if (draft.artifacts.some(a => a.kind === 'link' && (!a.url || !safePortfolioUrl(a.url, false)))) return setError(t('portfolio.unsafeUrl'))
    if (draft.credits.some(c => !ownedAIs.some(ai => ai.id === c.ai_instance_id))) return setError(t('portfolio.chooseAI'))
    onApply({ ...draft, title: draft.title.trim(), category: draft.category.trim() || 'general' })
  }
  return createPortal(<div className="portfolio-work-overlay"><div ref={shell} role="dialog" aria-modal="true" aria-labelledby="portfolio-work-title" tabIndex={-1} className="portfolio-work-dialog">
    <header><h3 id="portfolio-work-title">{t('portfolio.workDialog')}</h3><button type="button" onClick={onClose} aria-label={t('portfolio.cancel')}><X size={18} /></button></header>
    <div className="portfolio-work-fields">{error && <p role="alert" className="portfolio-error">{error}</p>}
      <div className="portfolio-work-top"><div className="portfolio-cover-field">
        <PortfolioCover url={draft.cover_url} api={api} />
        <label className="portfolio-upload">{uploading ? t('portfolio.uploading') : t('portfolio.upload')}<input type="file" accept="image/png,image/jpeg,image/webp" disabled={uploading} onChange={async e => {
          const file = e.target.files?.[0]; e.target.value = ''; if (!file) return
          setUploading(true); setError(null)
          try { const asset = await api.upload(aiInstanceId, file); if (mounted.current) patch({ cover_asset_id: asset.asset_id, cover_url: asset.url }) }
          catch { setError(t('portfolio.uploadError')) } finally { setUploading(false) }
        }} /></label><p className="portfolio-hint">{t('portfolio.coverHint')}</p>
        {draft.cover_url && <button type="button" onClick={() => patch({ cover_asset_id: null, cover_url: null })}>{t('portfolio.removeCover')}</button>}
      </div><div className="portfolio-work-main-fields">
        <label>{t('portfolio.workTitle')}<input value={draft.title} maxLength={160} onChange={e => patch({ title: e.target.value })} /></label>
        <label>{t('portfolio.category')}<input value={draft.category} maxLength={80} onChange={e => patch({ category: e.target.value })} /></label>
        <label>{t('portfolio.summary')}<textarea rows={4} value={draft.summary} maxLength={2000} onChange={e => patch({ summary: e.target.value })} /></label>
        <label>{t('portfolio.visibility')}<select value={draft.visibility} onChange={e => patch({ visibility: e.target.value as PortfolioWork['visibility'] })}><option value="private">{t('portfolio.private')}</option><option value="published">{t('portfolio.public')}</option></select></label>
      </div></div>
      <section><h4>{t('portfolio.link')}</h4><label className="portfolio-upload">{t('portfolio.uploadArtifact')}<input type="file" accept="image/png,image/jpeg,image/webp,application/pdf,text/plain,application/zip" disabled={uploading || draft.artifacts.length >= 12} onChange={async e => {
          const file = e.target.files?.[0]; e.target.value = ''; if (!file) return
          setUploading(true); setError(null)
          try { const asset = await api.upload(aiInstanceId, file); if (mounted.current) patch({ artifacts: [...draft.artifacts, { kind: 'asset', asset_id: asset.asset_id, label: file.name, url: asset.url }] }) }
          catch { setError(t('portfolio.uploadError')) } finally { setUploading(false) }
        }} /></label><p className="portfolio-hint">{t('portfolio.linkHint')}</p>
        {draft.artifacts.map((a, i) => <div className="portfolio-link-row" key={i}><input aria-label={`${t('portfolio.linkTitle')} ${i + 1}`} value={a.label} maxLength={160} onChange={e => patch({ artifacts: draft.artifacts.map((v, n) => n === i ? { ...v, label: e.target.value } : v) })} />{a.kind === 'link' ? <input type="url" aria-label={`${t('portfolio.link')} ${i + 1}`} value={a.url || ''} maxLength={2000} placeholder="https://" onChange={e => patch({ artifacts: draft.artifacts.map((v, n) => n === i ? { ...v, url: e.target.value } : v) })} /> : <span>{a.kind}</span>}<button type="button" aria-label={t('portfolio.remove')} onClick={() => patch({ artifacts: draft.artifacts.filter((_, n) => i !== n) })}><Trash2 size={16} /></button></div>)}
        <button type="button" disabled={draft.artifacts.length >= 12} onClick={() => patch({ artifacts: [...draft.artifacts, { kind: 'link', label: '', url: '' }] })}><Plus size={14} />{t('portfolio.addLink')}</button>
      </section>
      <section className="portfolio-private-notes"><h4>{t('portfolio.notes')}</h4><p className="portfolio-hint">{t('portfolio.notesHint')}</p><div className="portfolio-notes-grid">{(['criteria', 'strengths', 'limitations', 'provenance', 'tools_and_help'] as const).map(key => <label key={key}>{t(`portfolio.${key}`)}<textarea rows={3} maxLength={key === 'criteria' ? 8000 : 4000} value={draft.internal_notes[key]} onChange={e => patch({ internal_notes: { ...draft.internal_notes, [key]: e.target.value } })} /></label>)}</div><label>{t('portfolio.test_refs')}<textarea rows={2} value={draft.internal_notes.test_refs.join('\n')} onChange={e => patch({ internal_notes: { ...draft.internal_notes, test_refs: e.target.value.split('\n').slice(0, 20).map(s => s.slice(0, 1000)) } })} /></label></section>
      <details><summary>{t('portfolio.credits')}</summary><p className="portfolio-hint">{t('portfolio.creditsHint')}</p>{draft.credits.map((credit, i) => <div className="portfolio-link-row" key={i}><select aria-label={t('portfolio.chooseAI')} value={credit.ai_instance_id} onChange={e => patch({ credits: draft.credits.map((c, n) => n === i ? { ...c, ai_instance_id: e.target.value } : c) })}><option value="">{t('portfolio.chooseAI')}</option>{ownedAIs.map(ai => <option key={ai.id} value={ai.id}>{ai.name}</option>)}</select><input aria-label={t('portfolio.creditRole')} value={credit.role} maxLength={120} onChange={e => patch({ credits: draft.credits.map((c, n) => n === i ? { ...c, role: e.target.value } : c) })} /><button type="button" aria-label={t('portfolio.remove')} onClick={() => patch({ credits: draft.credits.filter((_, n) => n !== i) })}><Trash2 size={16} /></button></div>)}<button type="button" onClick={() => patch({ credits: [...draft.credits, { ai_instance_id: '', role: '' }] })} disabled={!ownedAIs.length}>{t('portfolio.addCredit')}</button></details>
      <details><summary>{t('portfolio.prompt')}</summary><p className="portfolio-hint">{t('portfolio.promptHint')}</p><textarea aria-label={t('portfolio.prompt')} rows={3} maxLength={4000} value={draft.example_prompt || ''} onChange={e => patch({ example_prompt: e.target.value })} /></details>
    </div><footer><button type="button" onClick={onClose}>{t('portfolio.cancel')}</button><button type="button" className="portfolio-primary" disabled={uploading} onClick={apply}>{t('portfolio.applyWork')}</button></footer>
  </div></div>, document.body)
}
