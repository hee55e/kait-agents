import { useEffect, useRef, useState } from 'react'
import { MessagesSquare } from 'lucide-react'
import { groupAiLimit, groupChatApi, GroupChatVersionError, type GroupSummary } from '../../../api/groupChatApi'
import { useTranslation } from '../../../locales'
import { Modal } from '../../ui/Modal'
import { useGroupRead, type PendingGroupMessages, type PendingGroupMessage } from './groupChatState'
import { GroupChatRoom } from './GroupChatRoom'
import { GroupChatError, RosterPicker } from './GroupChatControls'
import './groupChat.css'

function CreateGroup({ onCreated, onBack, supported, reloadSupport }: {
  onCreated: (room: GroupSummary) => void; onBack: () => void; supported: boolean; reloadSupport: () => void
}) {
  const { t } = useTranslation()
  const [name, setName] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const submitting = useRef(false)
  const valid = name.trim().length > 0 && selected.length >= 2 && selected.length <= groupAiLimit
  async function create() {
    if (!supported || !valid || submitting.current || error) return
    submitting.current = true
    setBusy(true)
    try { onCreated(await groupChatApi.create(name.trim(), selected)) }
    catch (error) {
      if (error instanceof GroupChatVersionError) reloadSupport()
      else setError(true)
    }
    finally { submitting.current = false; setBusy(false) }
  }
  return <form className="group-chat-stack" onSubmit={e => { e.preventDefault(); void create() }}>
    <label className="group-chat-field">
      {t('groupChat.roomName')}
      <input className="input-sm" value={name} onChange={e => setName(e.target.value)} maxLength={255} required disabled={busy} />
    </label>
    <fieldset className="group-chat-stack">
      <legend>{t('groupChat.selectAis')}</legend>
      <RosterPicker selected={selected} onChange={setSelected} max={groupAiLimit} disabled={busy} />
    </fieldset>
    {error && <GroupChatError label="groupChat.createError" />}
    <div className="group-chat-actions">
      <button type="button" className="btn-secondary" onClick={onBack} disabled={busy}>{t('groupChat.rooms')}</button>
      <button className="btn-primary" disabled={!supported || !valid || busy || error}>{t(busy ? 'groupChat.loading' : 'groupChat.create')}</button>
    </div>
  </form>
}

function SavedGroups({ onOpen, onCreate, supported }: { onOpen: (room: GroupSummary) => void; onCreate: () => void; supported: boolean }) {
  const { t } = useTranslation()
  const rooms = useGroupRead(groupChatApi.list)
  return <section className="group-chat-stack">
    <div className="group-chat-actions group-chat-split">
      <h3>{t('groupChat.rooms')}</h3>
      <button type="button" className="btn-primary" onClick={onCreate} disabled={!supported}>{t('groupChat.newRoom')}</button>
    </div>
    {rooms.loading && <p role="status">{t('groupChat.loading')}</p>}
    {rooms.error && <GroupChatError label="groupChat.listError" retry={rooms.reload} disabled={rooms.loading} />}
    {rooms.value?.length === 0 && !rooms.error && <p>{t('groupChat.noRooms')}</p>}
    <ul className="group-chat-rooms">
      {rooms.value?.map(room => <li key={room.session_id}>
        <button type="button" className="btn-secondary group-chat-row" onClick={() => onOpen(room)}>
          <MessagesSquare size={16} aria-hidden="true" /> <span>{room.name}</span>
        </button>
      </li>)}
    </ul>
  </section>
}

export function GroupChatDialog({ onClose, userId, pending, setPending }: {
  onClose: () => void; userId: string; pending: PendingGroupMessages; setPending: (id: string, value?: PendingGroupMessage) => void
}) {
  const { t } = useTranslation()
  const [view, setView] = useState<'list' | 'create' | GroupSummary>('list')
  const body = useRef<HTMLDivElement>(null)
  useEffect(() => { body.current?.focus() }, [view])
  const back = () => setView('list')
  const support = useGroupRead(groupChatApi.supportsGroupChat)
  const supported = support.value === true && !support.loading && !support.error
  return <Modal open onClose={onClose} size="lg" title={t('groupChat.title')} closeOnOverlay={false} className="group-chat-modal">
    <div className="group-chat-body group-chat-stack" ref={body} tabIndex={-1}>
      {typeof view === 'string' && <p className="text-ide-muted">{t('groupChat.description')}</p>}
      {support.loading && <p role="status">{t('groupChat.checkingSupport')}</p>}
      {support.error && <GroupChatError label="groupChat.capabilityError" retry={support.reload} disabled={support.loading} />}
      {support.value === false && !support.error && <GroupChatError label="groupChat.updateRequired" retry={support.reload} disabled={support.loading} />}
      {view === 'list' ? <SavedGroups onOpen={setView} onCreate={() => setView('create')} supported={supported} />
        : view === 'create' ? <CreateGroup onBack={back} onCreated={setView} supported={supported} reloadSupport={support.reload} />
          : <GroupChatRoom key={view.session_id} summary={view} onBack={back} userId={userId} pending={pending.get(view.session_id)} setPending={setPending} supported={supported} reloadSupport={support.reload} />}
    </div>
  </Modal>
}
