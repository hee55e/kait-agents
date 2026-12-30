import { useEffect, useState } from 'react'
import { Archive, History, ShieldAlert } from 'lucide-react'
import { apiClient } from '../../api/client'
import { useTranslation } from '../../locales'
import { Modal } from '../ui/Modal'
import SkillLifecyclePanel from './SkillLifecyclePanel'

type Deposit = { deposit_id: string; skills: string[] }
type Review = { text: string; sha256: string; truncated: boolean; execution_permitted: false }
const path = '/user/skills/quarantine/deposits'
const button = 'inline-flex min-h-9 items-center gap-2 rounded-xl bg-ide-panel px-3 text-xs font-semibold text-ide-text hover:bg-ide-hover disabled:opacity-50'
const field = 'block w-full rounded-lg border border-ide-border bg-ide-bg p-2 text-sm leading-6 text-ide-text'

function Quarantine({ onRefresh }: { onRefresh?: () => void }) {
  const { t } = useTranslation()
  const [deposits, setDeposits] = useState<Deposit[] | null>(null)
  const [choice, setChoice] = useState('')
  const [review, setReview] = useState<Review | null>(null)
  const [failed, setFailed] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    void apiClient.client.get<{ deposits: Deposit[] }>(path, { signal })
      .then(({ data }) => { if (!signal.aborted) setDeposits(data.deposits) })
      .catch(() => { if (!signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [])
  useEffect(() => {
    if (!choice) return
    const controller = new AbortController()
    const { signal } = controller
    void apiClient.client.get<Review>(`${path}/${choice}`, { signal })
      .then(({ data }) => {
        if (signal.aborted) return
        if (data.execution_permitted !== false || !data.text) { setFailed(true); return }
        setReview(data)
      })
      .catch(() => { if (!signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [choice])

  return <div className="h-full space-y-4 overflow-auto p-5 custom-scrollbar">
    <p className="flex gap-2 text-sm leading-6 text-ide-muted"><ShieldAlert size={17} className="mt-1 shrink-0" />{t('skills.libraryHistory.warning')}</p>
    {deposits && deposits.length === 0 && <p className="text-sm text-ide-muted">{t('skills.libraryHistory.empty')}</p>}
    {deposits && deposits.length > 0 && (
      <select className={field} aria-label={t('skills.libraryHistory.choose')} value={choice} disabled={saving} onChange={event => {
        setReview(null); setFailed(false); setSaved(false); setChoice(event.target.value)
      }}>
        <option value="">{t('skills.libraryHistory.choose')}</option>
        {deposits.flatMap(deposit => deposit.skills.map(name => {
          const value = `${encodeURIComponent(deposit.deposit_id)}/${encodeURIComponent(name)}`
          return <option key={value} value={value}>{name} · {deposit.deposit_id.slice(0, 10)}</option>
        }))}
      </select>
    )}
    {failed && <p role="alert" className="text-sm text-[color:var(--status-danger-text)]">{t('skills.libraryHistory.failed')}</p>}
    {!failed && (!deposits || (choice && !review)) && <p role="status">{t('skills.lifecycle.admission.loading')}</p>}
    {review && <>
      <p className="break-all font-mono text-xs text-ide-muted">SHA-256 · {review.sha256}</p>
      <pre dir="auto" className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-ide-panel p-4 font-mono text-xs leading-6 text-ide-text">{review.text}</pre>
      {review.truncated ? <p role="alert">{t('skills.libraryHistory.truncated')}</p> : saved ? (
        <p role="status" className="text-sm text-[color:var(--status-success-text)]">{t('skills.libraryHistory.saved')}</p>
      ) : <form className="space-y-3 text-sm" onSubmit={async event => {
        event.preventDefault()
        if (saving) return
        const data = new FormData(event.currentTarget)
        const name = String(data.get('name') ?? '').trim()
        const description = String(data.get('description') ?? '').trim()
        const body = String(data.get('body') ?? '').trim()
        if (!name || !description || !body || body === review.text.trim()) { setFailed(true); return }
        setSaving(true); setFailed(false)
        try {
          // No auto-copy, no resources, no frontmatter, no overwrite and no admission.
          await apiClient.createUserSkill({ name, description, body, source_ref: `quarantine:${review.sha256}` })
          setSaved(true); onRefresh?.()
        } catch { setFailed(true) } finally { setSaving(false) }
      }}>
        <p className="leading-6 text-ide-muted">{t('skills.libraryHistory.draft')}</p>
        <label className="block">{t('skills.author.name')}<input className={field} name="name" maxLength={120} required /></label>
        <label className="block">{t('skills.author.description')}<input className={field} name="description" maxLength={1024} required /></label>
        <label className="block">{t('skills.author.body')}<textarea className={field} rows={5} name="body" maxLength={200000} required /></label>
        <button className={button} type="submit" disabled={saving}>{t('skills.libraryHistory.save')}</button>
      </form>}
    </>}
  </div>
}

export default function SkillLibraryHistory({ onRefresh }: { onRefresh?: () => void }) {
  const { t } = useTranslation()
  const [tab, setTab] = useState<'history' | 'quarantine' | null>(null)
  return <>
    <button type="button" className={button} onClick={() => setTab('history')}><History size={14} />{t('skills.libraryHistory.title')}</button>
    {tab && <Modal open size="3xl" title={t('skills.libraryHistory.title')} onClose={() => setTab(null)} className="flex h-[80vh] flex-col overflow-hidden">
      <div className="flex flex-wrap gap-2 px-5 pb-3">
        <button type="button" aria-pressed={tab === 'history'} className={`${button} aria-pressed:text-ide-accent`} onClick={() => setTab('history')}><History size={15} />{t('skills.libraryHistory.history')}</button>
        <button type="button" aria-pressed={tab === 'quarantine'} className={`${button} aria-pressed:text-ide-accent`} onClick={() => setTab('quarantine')}><Archive size={15} />{t('skills.libraryHistory.quarantine')}</button>
      </div>
      <div className="min-h-0 flex-1 border-t border-ide-border">
        {tab === 'history' ? <SkillLifecyclePanel onRevisionTrashed={onRefresh} onRevisionRestored={onRefresh} /> : <Quarantine onRefresh={onRefresh} />}
      </div>
    </Modal>}
  </>
}
