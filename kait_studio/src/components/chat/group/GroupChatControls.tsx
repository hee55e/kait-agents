import { useCallback, useRef, useState } from 'react'
import { useTranslation, type TranslationKey } from '../../../locales'
import { loadAIInstancesCached } from '../../../resources/aiCatalogResource'
import AIIdentityAvatar from '../../ui/AIIdentityAvatar'
import { useGroupRead } from './groupChatState'

type GroupKey = Extract<TranslationKey, `groupChat.${string}`>

export function GroupChatError({ label, retry, disabled }: { label: GroupKey; retry?: () => void; disabled?: boolean }) {
  const { t } = useTranslation()
  return <div className="group-chat-error" role="alert">
    <span>{t(label)}</span>
    {retry && <button type="button" className="btn-secondary" onClick={retry} disabled={disabled}>{t('groupChat.retry')}</button>}
  </div>
}

export function RosterPicker({ selected, onChange, max, excluded = [], disabled }: {
  selected: string[]; onChange: (ids: string[]) => void; max: number; excluded?: string[]; disabled: boolean
}) {
  const { t, locale } = useTranslation()
  const [query, setQuery] = useState('')
  const forceReload = useRef(false)
  const load = useCallback(() => loadAIInstancesCached({ force: forceReload.current }), [])
  const roster = useGroupRead(load)
  const normalizedQuery = query.trim().normalize('NFC').toLocaleLowerCase(locale)
  const unique = new Map(roster.value?.flatMap(ai => ai.ai_instance_id && ai.name?.trim()
    ? [[ai.ai_instance_id, { ...ai, name: ai.name }] as const] : []))
  const visible = Array.from(unique).filter(([id, ai]) => !excluded.includes(id)
    && ai.name.normalize('NFC').toLocaleLowerCase(locale).includes(normalizedQuery))
  return <div className="group-chat-stack">
    <label className="group-chat-field">
      {t('groupChat.search')}
      <input className="input-sm" type="search" value={query} onChange={e => setQuery(e.target.value)} />
    </label>
    {max !== 1 && <p role="status">{t('groupChat.selected', { count: selected.length })}</p>}
    {roster.loading && <p role="status">{t('groupChat.loading')}</p>}
    {roster.error && <GroupChatError label="groupChat.rosterError" disabled={roster.loading}
      retry={() => { forceReload.current = true; roster.reload() }} />}
    {roster.value && !roster.loading && !roster.error && visible.length === 0 && <p>{t('groupChat.noAis')}</p>}
    <ul className="group-chat-picker">
      {visible.map(([id, ai]) => {
        const checked = selected.includes(id)
        return <li key={id}>
          <label className="group-chat-row">
            <input type={max === 1 ? 'radio' : 'checkbox'} checked={checked} name="group-ai-selection"
              disabled={disabled || roster.error || roster.loading || (max > 1 && !checked && selected.length >= max)}
              onChange={() => onChange(max === 1 ? [id] : checked ? selected.filter(value => value !== id) : [...selected, id])} />
            <AIIdentityAvatar ai={ai} size="xs" decorative />
            <span>{ai.name}</span>
          </label>
        </li>
      })}
    </ul>
  </div>
}

