import { useEffect, useRef, useState } from 'react'
import { apiClient } from '../../api/client'
import type { SkillUsageExample, UserSkill } from '../../api/skills.contract'
import { useTranslation } from '../../locales'
import { invalidateAvailableSkillsCache } from '../../resources/skillDiscoveryResource'
import { Modal, ModalBody } from '../ui/Modal'
import SkillStatusSwitch from './SkillStatusSwitch'
import { readSkillUsageExamples } from './SkillUsageExamples'

export function validSkillUsageExamples(examples: SkillUsageExample[]): boolean {
  return examples.length <= 10 && examples.every(({ title, prompt }) => [...title].length <= 120 && Boolean(prompt.trim()) && [...prompt].length <= 4000)
}

function SkillAuthorForm({ skill, onSaved, onCancel, onBusyChange }: {
  skill: UserSkill | null
  onSaved: (skill: UserSkill) => void
  onCancel: () => void
  onBusyChange: (busy: boolean) => void
}) {
  const { t } = useTranslation()
  const [name, setName] = useState(skill?.name || '')
  const [displayName, setDisplayName] = useState(skill?.display_name || '')
  const [description, setDescription] = useState(skill?.description || '')
  const [whenToUse, setWhenToUse] = useState(skill?.when_to_use || '')
  const [body, setBody] = useState(skill?.body || '')
  const [examples, setExamples] = useState(() => readSkillUsageExamples(skill?.usage_examples))
  const [examplesTouched, setExamplesTouched] = useState(false)
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState(false)
  const pending = useRef(false)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const valid = Boolean(name.trim()) && validSkillUsageExamples(examples)
  const updateExamples = (next: SkillUsageExample[]) => { setExamples(next); setExamplesTouched(true) }
  const fieldClass = 'mt-1 w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm leading-relaxed text-ide-text'
  return <form className="space-y-4" onSubmit={async (event) => {
    event.preventDefault()
    if (!valid || pending.current) return
    pending.current = true
    setSaving(true)
    onBusyChange(true)
    setFailed(false)
    // No frontmatter replacement: backend owns merging the canonical examples field.
    const data = {
      display_name: displayName, description, when_to_use: whenToUse, body,
      ...(examplesTouched ? { usage_examples: examples } : {}),
    }
    try {
      const saved = skill
        ? await apiClient.updateUserSkill(skill.skill_id, data)
        : await apiClient.createUserSkill({ ...data, name: name.trim() })
      invalidateAvailableSkillsCache()
      if (mounted.current) onSaved(saved)
    } catch { if (mounted.current) setFailed(true) }
    finally { pending.current = false; if (mounted.current) { setSaving(false); onBusyChange(false) } }
  }}>
    <fieldset disabled={saving} className="space-y-4">
      <label className="block text-sm">{t('skills.author.name')}<input required value={name} disabled={Boolean(skill)} onChange={(event) => setName(event.target.value)} className={fieldClass} /></label>
      <label className="block text-sm">{t('skills.author.displayName')}<input value={displayName} onChange={(event) => setDisplayName(event.target.value)} className={fieldClass} /></label>
      <label className="block text-sm">{t('skills.author.description')}<textarea value={description} onChange={(event) => setDescription(event.target.value)} className={fieldClass} rows={2} /></label>
      <label className="block text-sm">{t('skills.author.whenToUse')}<textarea value={whenToUse} onChange={(event) => setWhenToUse(event.target.value)} className={fieldClass} rows={2} /></label>
      <label className="block text-sm">{t('skills.author.body')}<textarea value={body} onChange={(event) => setBody(event.target.value)} className={fieldClass} rows={6} /></label>
      <section className="space-y-3">
        <h4 className="text-sm font-semibold">{t('skills.author.examples')}</h4>
        <p className="text-sm leading-relaxed text-ide-muted">{t('skills.author.limits')}</p>
        {examples.map((example, index) => <fieldset key={index} className="space-y-3 rounded-xl border border-ide-border p-3">
          <legend className="px-1 text-sm">{t('skills.author.exampleNumber', { number: index + 1 })}</legend>
          <label className="block text-sm">{t('skills.author.exampleTitle')}<input value={example.title} onChange={(event) => updateExamples(examples.map((item, i) => i === index ? { ...item, title: event.target.value } : item))} className={fieldClass} /></label>
          <label className="block text-sm">{t('skills.author.prompt')}<textarea required value={example.prompt} onChange={(event) => updateExamples(examples.map((item, i) => i === index ? { ...item, prompt: event.target.value } : item))} className={fieldClass} rows={3} /></label>
          <button type="button" className="min-h-9 rounded-lg px-3 hover:bg-ide-hover" onClick={() => updateExamples(examples.filter((_, i) => i !== index))}>{t('skills.author.removeExample')}</button>
        </fieldset>)}
        <button type="button" disabled={examples.length >= 10} className="min-h-9 rounded-lg bg-ide-panel px-3 text-sm disabled:opacity-50" onClick={() => updateExamples([...examples, { title: '', prompt: '' }])}>{t('skills.author.addExample')}</button>
        {!validSkillUsageExamples(examples) && <p role="alert" className="text-sm leading-relaxed text-[color:var(--status-danger-text)]">{t('skills.author.invalidExamples')}</p>}
      </section>
      {failed && <p role="alert" className="text-sm">{t('skills.author.saveFailed')}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={!valid} className="min-h-10 rounded-lg bg-ide-active px-4 text-sm font-semibold disabled:opacity-50">{t(saving ? 'skills.author.saving' : 'skills.author.save')}</button>
        <button type="button" onClick={onCancel} className="min-h-10 rounded-lg px-4 text-sm hover:bg-ide-hover">{t('skills.author.cancel')}</button>
      </div>
    </fieldset>
  </form>
}

// Only owner DB rows from /user/skills enter this editor. Catalog source_kind is not edit authority.
export default function UserSkillSettingsModal({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const { t } = useTranslation()
  const [rows, setRows] = useState<UserSkill[]>([])
  const [selected, setSelected] = useState<UserSkill | null | undefined>(undefined)
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)
  const [pendingToggleId, setPendingToggleId] = useState<string | null>(null)
  const [toggleFailed, setToggleFailed] = useState(false)
  const generation = useRef(0)
  useEffect(() => {
    let active = true
    Promise.all([apiClient.listUserSkills(null, true), apiClient.listUserSkills(null, false)]).then(([enabled, disabled]) => {
      if (!active) return
      // The active/inactive query split is the only authority for on/off state, so it is
      // recorded on each row instead of being flattened away by the merge.
      const merged = [
        ...enabled.map((row) => ({ ...row, is_active: true })),
        ...disabled.map((row) => ({ ...row, is_active: false })),
      ]
      setRows(Array.from(new Map(merged.map((row) => [row.skill_id, row])).values()))
    }).catch(() => { if (active) setFailed(true) }).finally(() => { if (active) setLoading(false) })
    return () => { active = false; generation.current += 1 }
  }, [])
  const enabledCount = rows.filter((row) => row.is_active !== false).length
  const disabledCount = rows.length - enabledCount
  const toggleRowActive = async (row: UserSkill) => {
    const next = row.is_active === false
    setPendingToggleId(row.skill_id)
    setToggleFailed(false)
    try {
      const updated = await apiClient.updateUserSkill(row.skill_id, { is_active: next })
      invalidateAvailableSkillsCache()
      setRows((current) => current.map((item) => item.skill_id === row.skill_id ? { ...item, ...updated, skill_id: item.skill_id, is_active: next } : item))
      onSaved()
    } catch { setToggleFailed(true) }
    finally { setPendingToggleId(null) }
  }
  return <Modal open onClose={busy ? undefined : onClose} closeOnEsc={!busy} closeOnOverlay={!busy} showCloseButton={!busy} title={t('skills.author.manage')} size="lg">
    <ModalBody className="space-y-4 text-ide-text">
      <p className="text-sm leading-relaxed text-ide-muted">{t('skills.author.dbOnly')}</p>
      {selected === undefined ? <>
        <button type="button" disabled={loading} className="min-h-10 rounded-lg bg-ide-panel px-4 text-sm font-semibold disabled:opacity-50" onClick={() => { generation.current += 1; setSelected(null); setSaved(false); setFailed(false) }}>{t('skills.author.register')}</button>
        {saved && <p role="status" className="text-sm">{t('skills.author.saved')}</p>}
        {loading && <p role="status" className="text-sm">{t('skills.author.loading')}</p>}
        {failed && <p role="alert" className="text-sm">{t('skills.author.loadFailed')}</p>}
        {!loading && !failed && rows.length === 0 && <p className="text-sm">{t('skills.author.empty')}</p>}
        {rows.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 text-xs text-ide-muted">
            <span className="rounded-full bg-ide-panel px-2.5 py-1 font-semibold text-ide-text">
              {t('skills.author.statusSummary', { total: rows.length, on: enabledCount, off: disabledCount })}
            </span>
          </div>
        )}
        {toggleFailed && <p role="alert" className="text-sm text-[color:var(--status-danger-text)]">{t('skills.author.toggleFailed')}</p>}
        <ul className="space-y-2">{rows.map((row) => {
          const rowActive = row.is_active !== false
          return <li key={row.skill_id} className="flex items-center gap-2 rounded-lg bg-ide-panel px-2 py-1">
            <button type="button" disabled={loading || busy} aria-label={t('skills.author.editNamed', { name: row.display_name || row.name })} className="flex min-h-10 min-w-0 flex-1 items-center justify-between gap-3 rounded-lg px-2 py-1 text-left text-sm disabled:opacity-50" onClick={async () => {
              const request = ++generation.current
              setLoading(true); setFailed(false); setSaved(false)
              try { const detail = await apiClient.getUserSkill(row.skill_id); if (request === generation.current) setSelected(detail) }
              catch { if (request === generation.current) setFailed(true) }
              finally { if (request === generation.current) setLoading(false) }
            }}>
              <span className={rowActive ? 'min-w-0 flex-1 break-words' : 'min-w-0 flex-1 break-words text-ide-muted'}>{row.display_name || row.name}</span>
              <span className="shrink-0 text-xs font-medium text-ide-muted">{t('skills.author.edit')}</span>
            </button>
            <SkillStatusSwitch
              compact
              checked={rowActive}
              loading={pendingToggleId === row.skill_id}
              disabled={loading || busy || pendingToggleId !== null}
              label={t(rowActive ? 'skills.browser.disableSkill' : 'skills.browser.enableSkill', { name: row.display_name || row.name })}
              onClick={() => { void toggleRowActive(row) }}
            />
          </li>
        })}</ul>
      </> : <SkillAuthorForm key={selected?.skill_id || 'new'} skill={selected} onBusyChange={setBusy} onCancel={() => setSelected(undefined)} onSaved={(result) => {
        setRows((current) => [result, ...current.filter((row) => row.skill_id !== result.skill_id)])
        setBusy(false); setSelected(undefined); setSaved(true); onSaved()
      }} />}
    </ModalBody>
  </Modal>
}
