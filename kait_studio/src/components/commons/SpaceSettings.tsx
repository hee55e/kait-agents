import { useEffect, useMemo, useState } from 'react'
import { Check, Search, X } from 'lucide-react'
import type { CommonsApi, Directory, Roster } from '../../api/commonsApi'
import { Modal } from '../ui/Modal'
import { failure, type Text, type Label } from './shared'

export function SpaceSettings({ api, current, preferred, labelFor, close, saved }: {
  api: CommonsApi; current?: string; preferred?: string; labelFor: Text; close: () => void; saved: (space: string) => void
}) {
  const [directory, setDirectory] = useState<Directory>()
  const [error, setError] = useState<Label>()
  const [attempt, setAttempt] = useState(0)
  const [space, setSpace] = useState('')
  const [title, setTitle] = useState('')
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [adding, setAdding] = useState(!current)
  useEffect(() => {
    const controller = new AbortController()
    setError(undefined)
    api.directory(controller.signal).then(d => {
      if (controller.signal.aborted) return
      setDirectory(d)
      const existing = d.rooms.find(r => r.space === current)
      const scope = d.candidates.find(c => c.id === preferred)?.parent
      const proposal = scope && !d.rooms.some(r => r.space === scope) ? scope : ''
      setSpace(existing?.space ?? proposal); setTitle(existing?.title ?? labelFor('suggested'))
      setSelected(existing?.members ?? [])
    }).catch(e => { if (!controller.signal.aborted) setError(failure(e)) })
    return () => controller.abort()
  }, [api, current, preferred, labelFor, attempt])
  const open = directory?.rooms.find(r => r.space === space)
  const choices = useMemo(() => [...new Set(directory?.candidates.map(c => c.parent))].filter(path =>
    !directory?.rooms.some(r => r.space === path)), [directory])
  const people = directory?.candidates.filter(c => c.category === space || c.category.startsWith(space + '.')) ?? []
  const filter = query.trim().toLowerCase()
  const visible = people.filter(p => `${p.name} ${p.category}`.toLowerCase().includes(filter))
  const matches = new Set(visible.map(p => p.id))
  const allChecked = visible.every(p => selected.includes(p.id))
  const toggleVisible = () => setSelected(current => allChecked
    ? current.filter(id => !matches.has(id)) : [...new Set([...current, ...matches])])
  const members = people.filter(p => selected.includes(p.id)).map(p => p.id)
  const invalid = (open?.members ?? []).filter(id => !people.some(p => p.id === id)).length
  const enough = !!open || people.some(c => c.parent === space && members.includes(c.id))
  const apply = async () => {
    const data: Roster = { space, title: title.trim(), version: open?.version ?? 0, members }
    setError(undefined); setBusy(true)
    try { await api.configure(data); saved(space) } catch (e) { setError(failure(e)) } finally { setBusy(false) }
  }
  return <Modal open aria-label={labelFor('roster')} onClose={busy ? undefined : close} closeOnOverlay={false} showCloseButton={false} mobileLayout="fullscreen" size="lg" overlayClassName="kc-overlay" className="kc-settings kc-ui modal-solid">
    <header className="kc-heading"><strong>{labelFor(adding ? 'create' : 'roster')}</strong><span className="kc-grow" /><button type="button" aria-label={labelFor('close')} onClick={close} disabled={busy}><X /></button></header>
    {!directory && !error && <p role="status">{labelFor('loading')}</p>}
    {directory && <>
      <label>{labelFor('title')}<input className="kc-input" value={title} maxLength={56} onChange={e => setTitle(e.target.value)} /></label>
      <label>{labelFor('category')}
        {adding ? <select value={space} className="kc-input" onChange={e => { setSpace(e.target.value); setSelected([]); setQuery('') }}>
          <option value="">{labelFor('choose')}</option>{choices.map(p => <option key={p}>{p}</option>)}
        </select> : <span className="kc-fixed-path">{space}</span>}
      </label>
      <p>{labelFor(!directory.candidates.length ? 'noCategory' : 'rosterNote')}</p>
      {invalid > 0 && <p role="alert">{labelFor('outside', { count: invalid })}</p>}
      <div className="kc-roster-line"><b>{labelFor('members')} · {members.length}/{people.length}</b>
        {visible.length > 0 && <button type="button" disabled={busy} onClick={toggleVisible}>
          {filter ? labelFor(allChecked ? 'clearMatches' : 'selectMatches', { count: visible.length })
            : labelFor(allChecked ? 'unselectAll' : 'selectAll')}
        </button>}
      </div>
      {people.length > 6 && <label className="kc-find"><Search size={16} /><input value={query} placeholder={labelFor('switchList')} aria-label={labelFor('switchList')} onChange={e => setQuery(e.target.value)} /></label>}
      <div className="kc-candidates">
        {visible.map(p => <label key={p.id}><input type="checkbox" disabled={busy} checked={selected.includes(p.id)} onChange={e => setSelected(e.target.checked ? [...selected, p.id] : selected.filter(id => id !== p.id))} />
          <span><b>{p.name}</b><small>{p.category}</small></span></label>)}
      </div>
      {filter && !visible.length && <small>{labelFor('notFound')}</small>}
      {space && !enough && <small>{labelFor('chooseParent')}</small>}
    </>}
    {error && <p role="alert">{labelFor(error)} <button type="button" onClick={() => setAttempt(v => v + 1)}>{labelFor('retry')}</button></p>}
    <footer className="kc-roster-line">
      {!adding && choices.length > 0 && <button type="button" onClick={() => { setAdding(true); setSpace(''); setSelected([]); setTitle(''); setQuery('') }}>{labelFor('addRoom')}</button>}
      <span className="kc-grow" />
      <button type="button" className="kc-primary" disabled={!title.trim() || !space || !enough || busy || members.length > 512} onClick={apply}><Check size={16} />{labelFor(open ? 'apply' : 'create')}</button>
    </footer>
  </Modal>
}
