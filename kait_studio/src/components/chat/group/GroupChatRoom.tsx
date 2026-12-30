import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { groupAiLimit, groupChatApi, groupMessageLimit, GroupChatVersionError, type GroupMessage, type GroupSummary, type GroupTurnInput } from '../../../api/groupChatApi'
import { useTranslation } from '../../../locales'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import AIIdentityAvatar from '../../ui/AIIdentityAvatar'
import Avatar from '../../ui/Avatar'
import { GroupChatError, RosterPicker } from './GroupChatControls'
import { activeTurn, newGroupMessageId, useGroupRead, useGroupTimeline, type PendingGroupMessage } from './groupChatState'

export function GroupChatRoom({ summary, userId, onBack, pending, setPending, supported, reloadSupport }: {
  summary: GroupSummary; userId: string; onBack: () => void
  supported: boolean; reloadSupport: () => void
  pending?: PendingGroupMessage; setPending: (id: string, value?: PendingGroupMessage) => void
}) {
  const { t, locale } = useTranslation()
  const id = summary.session_id
  const readRoom = useCallback((signal: AbortSignal) => groupChatApi.room(id, signal), [id])
  const room = useGroupRead(readRoom)
  const [draft, setDraft] = useState('')
  const [target, setTarget] = useState('')
  const [adding, setAdding] = useState(false)
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState<'send' | 'stop' | 'add' | null>(null)
  const locked = useRef(false)
  const [stopError, setStopError] = useState(false)
  const [addError, setAddError] = useState(false)
  const timeline = useGroupTimeline(id, busy === 'send' || busy === 'stop' || Boolean(pending && pending.turnId === undefined), Boolean(room.value) && supported)
  const { turn } = timeline
  const participants = room.value?.participants ?? []
  const ai = participants.filter(p => p.participant_type === 'ai')
  const participantsById = new Map(participants.map(p => [p.participant_id, p]))
  const isOwner = summary.owner_id === userId
  const targetId = isOwner && ai.some(p => p.participant_id === target) ? target : ''
  const pendingFailed = Boolean(pending && pending.turnId && pending.turnId === turn?.turn_id && turn.status === 'failed')
  const pendingSuperseded = Boolean(pending?.turnId && turn && pending.turnId !== turn.turn_id)
  const deliveryUnknown = pending?.turnId === null
  const canSend = Boolean(supported && room.value && !room.error && !room.loading && !busy && !activeTurn(turn))
  const scroll = useRef<HTMLOListElement>(null)
  const stickToBottom = useRef(true)
  const [older, setOlder] = useState<GroupMessage[] | null>(null)
  const [olderError, setOlderError] = useState(false)
  const [olderExhausted, setOlderExhausted] = useState(false)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const olderRead = useRef<AbortController | null>(null)
  const history = older ? Array.from(new Map([...older, ...(timeline.history ?? [])].map(message => [message.id, message])).values()).sort((a, b) => a.id - b.id) : timeline.history
  const firstMessageId = history?.[0]?.id
  const lastMessageId = history?.at(-1)?.id
  useEffect(() => () => olderRead.current?.abort(), [])
  async function loadOlder() {
    if (!supported || !history || firstMessageId === undefined || olderRead.current || olderExhausted) return
    const controller = new AbortController()
    olderRead.current = controller
    setLoadingOlder(true)
    setOlderError(false)
    try {
      const page = await groupChatApi.history(id, controller.signal, firstMessageId)
      if (controller.signal.aborted) return
      stickToBottom.current = false
      if (scroll.current) restoreScroll.current = { top: scroll.current.scrollTop, height: scroll.current.scrollHeight }
      setOlder([...page, ...history])
      setOlderExhausted(page.length < 80)
    } catch {
      if (!controller.signal.aborted) setOlderError(true)
    } finally {
      olderRead.current = null
      if (!controller.signal.aborted) setLoadingOlder(false)
    }
  }
  const restoreScroll = useRef<{ top: number; height: number } | null>(null)
  useLayoutEffect(() => {
    if (restoreScroll.current && scroll.current) {
      scroll.current.scrollTop = restoreScroll.current.top + scroll.current.scrollHeight - restoreScroll.current.height
      restoreScroll.current = null
    }
  }, [older])
  useLayoutEffect(() => {
    if (scroll.current && stickToBottom.current) scroll.current.scrollTop = scroll.current.scrollHeight
  }, [lastMessageId])

  useEffect(() => {
    if (pendingSuperseded || (pending?.turnId && pending.turnId === turn?.turn_id && (turn.status === 'completed' || turn.status === 'stopped'))) setPending(id)
  }, [id, pending, pendingSuperseded, setPending, turn])

  async function send(input?: GroupTurnInput) {
    if (!canSend || locked.current || (!input && (!turn || timeline.statusError || !draft.trim() || pending))) return
    const request = input ?? { message_content: draft.trim(), client_message_id: newGroupMessageId(), ...(targetId ? { target_id: targetId } : {}) }
    locked.current = true
    setStopError(false)
    setBusy('send')
    setPending(id, { input: request })
    if (!input) { setDraft(''); setTarget(''); stickToBottom.current = true }
    try {
      const result = await groupChatApi.send(id, request)
      timeline.setTurn(result)
      setPending(id, result.status === 'completed' || result.status === 'stopped' ? undefined : { input: request, turnId: result.turn_id })
    } catch (error) {
      if (error instanceof GroupChatVersionError) reloadSupport()
      setPending(id, { input: request, turnId: null })
    }
    finally { locked.current = false; setBusy(null); timeline.refresh() }
  }

  async function stop() {
    if (!supported || locked.current || !activeTurn(turn) || !turn?.turn_id) return
    locked.current = true
    setBusy('stop')
    setStopError(false)
    try { timeline.setTurn(await groupChatApi.stop(id, turn.turn_id)) }
    catch (error) {
      if (error instanceof GroupChatVersionError) reloadSupport()
      else setStopError(true)
    }
    finally { locked.current = false; setBusy(null); timeline.refresh() }
  }

  const canAdd = supported && summary.owner_id === userId && !room.error && !room.loading && ai.length < groupAiLimit
  async function add() {
    const [participant] = selected
    if (!canAdd || !participant || participantsById.has(participant) || locked.current) return
    locked.current = true
    setBusy('add')
    setAddError(false)
    try {
      await groupChatApi.addAi(id, participant)
      setAdding(false)
      setSelected([])
    } catch (error) {
      if (error instanceof GroupChatVersionError) reloadSupport()
      else setAddError(true)
    }
    finally { room.reload(); locked.current = false; setBusy(null) }
  }

  return <section className="group-chat-stack" aria-label={summary.name}>
    <div className="group-chat-actions group-chat-split">
      <button className="btn-secondary" type="button" onClick={onBack}>{t('groupChat.rooms')}</button>
      <button className="btn-secondary" type="button" disabled={room.loading} onClick={() => { room.reload(); timeline.refresh() }}>{t('groupChat.refresh')}</button>
    </div>
    <h3>{room.value?.name ?? summary.name}</h3>
    {room.loading && <p role="status">{t('groupChat.loading')}</p>}
    {room.error && <GroupChatError label="groupChat.roomError" retry={room.reload} disabled={room.loading} />}
    {room.value && <>
      <details className="group-chat-members" open={adding || undefined}>
        <summary>{t('groupChat.members', { count: participants.length })}</summary>
        <ul className="group-chat-member-list">
          {participants.map(p => <li key={p.participant_id}>
            {p.participant_type === 'ai' || p.participant_type === 'remote_ai'
              ? <AIIdentityAvatar aiInstanceId={p.participant_id} profileImageUrl={p.avatar_url} size="xs" decorative />
              : <Avatar src={toRenderableProfileImageUrl(p.avatar_url) ?? undefined} alt="" size="xs" />}
            <span>{p.display_name} <small>· {t(p.participant_type.endsWith('ai') ? 'groupChat.ai' : 'groupChat.person')}</small></span>
          </li>)}
        </ul>
      </details>
      {canAdd && !adding && <div><button className="btn-secondary" type="button" onClick={() => setAdding(true)}>{t('groupChat.addAi')}</button></div>}
      {adding && <fieldset className="group-chat-stack">
        <legend>{t('groupChat.addAi')}</legend>
        <RosterPicker selected={selected} onChange={setSelected} max={1} excluded={participants.map(p => p.participant_id)} disabled={!canAdd || Boolean(busy)} />
        {addError && <GroupChatError label="groupChat.addError" />}
        <div className="group-chat-actions">
          <button className="btn-secondary" type="button" disabled={busy === 'add'} onClick={() => { setAdding(false); setSelected([]); setAddError(false) }}>{t('common.cancel')}</button>
          <button className="btn-primary" type="button" disabled={!canAdd || !selected[0] || participantsById.has(selected[0]) || Boolean(busy)} onClick={() => void add()}>{t(busy === 'add' ? 'groupChat.loading' : 'groupChat.confirmAdd')}</button>
        </div>
      </fieldset>}
      <h4>{t('groupChat.recent')}</h4>
      {timeline.historyError && <GroupChatError label="groupChat.historyError" retry={timeline.refresh} />}
      {supported && !timeline.history && !timeline.historyError && <p role="status">{t('groupChat.loading')}</p>}
      {timeline.history?.length === 0 && !timeline.historyError && <p>{t('groupChat.empty')}</p>}
      {supported && !olderExhausted && (older || (timeline.history?.length ?? 0) >= 80) && <div>
        <button type="button" className="btn-secondary" disabled={loadingOlder} onClick={() => void loadOlder()}>
          {t(loadingOlder ? 'groupChat.loading' : 'groupChat.loadOlder')}
        </button>
      </div>}
      {olderError && <GroupChatError label="groupChat.olderError" />}
      {Boolean(history?.length) && <ol className="group-chat-timeline" ref={scroll} tabIndex={0} aria-label={t('groupChat.recent')}
        onScroll={e => { const node = e.currentTarget; stickToBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 32 }}>
        {history?.map(message => {
          const sender = participantsById.get(message.sender_id)
          const name = message.sender_name || sender?.display_name || t('groupChat.unknown')
          const fromAi = message.sender_type === 'ai' || message.sender_type === 'remote_ai'
          const mine = !fromAi && message.sender_id === userId
          const date = new Date(message.timestamp)
          return <li key={message.id} className="group-chat-message" data-mine={mine}>
            {fromAi ? <AIIdentityAvatar aiInstanceId={message.sender_id} profileImageUrl={sender?.avatar_url} size="xs" decorative />
              : <Avatar src={toRenderableProfileImageUrl(sender?.avatar_url) ?? undefined} alt="" size="xs" />}
            <div className="group-chat-message-content">
              <div className="group-chat-message-byline">
                <strong>{name}</strong><small>{t(fromAi ? 'groupChat.ai' : sender?.role === 'manager' ? 'groupChat.deputy' : 'groupChat.person')}</small>
                {!Number.isNaN(date.valueOf()) && <time dateTime={message.timestamp} title={date.toLocaleString(locale)}>{date.toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' })}</time>}
              </div>
              <p className="group-chat-bubble" dir="auto">{message.target_id && <><strong>@{participantsById.get(message.target_id)?.display_name ?? t('groupChat.formerMember')}</strong>{' '}</>}{message.content.text}</p>
            </div>
          </li>
        })}
      </ol>}
      {timeline.statusError && <GroupChatError label="groupChat.statusError" retry={timeline.refresh} />}
      {stopError && <GroupChatError label="groupChat.stopError" />}
      {(turn?.status === 'queued' || turn?.status === 'running' || turn?.status === 'stopped') && <p role="status">{t(`groupChat.${turn.status}`)}</p>}
      {turn?.status === 'failed' && <div className="group-chat-error" role="alert">
        <span>{t('groupChat.failed')}</span>
        {turn.error === 'group_chat_requires_one_llm_processor' && <span>{t('groupChat.modelSelectionFailed')}</span>}
        {(turn.error === 'unsupported_group_chat_provider' || turn.error === 'unsupported_group_chat_provider_transport' || turn.error === 'group_chat_model_not_configured') && <span>{t('groupChat.modelUnavailable')}</span>}
      </div>}
      {pending && (deliveryUnknown || pendingFailed) && <div className="group-chat-stack group-chat-retry">
        {deliveryUnknown && <GroupChatError label="groupChat.sendError" />}
        <p className="group-chat-bubble" dir="auto">{pending.input.message_content}</p>
        <div className="group-chat-actions">
          {deliveryUnknown ? <button type="button" className="btn-secondary" disabled={!canSend} onClick={() => void send(pending.input)}>{t('groupChat.retryMessage')}</button>
            : <button type="button" className="btn-secondary" disabled={!canSend || Boolean(draft.trim())} onClick={() => {
              setDraft(pending.input.message_content); setTarget(pending.input.target_id ?? ''); setPending(id)
            }}>{t('groupChat.editAsNew')}</button>}
          <button type="button" className="btn-secondary" disabled={Boolean(busy)} onClick={() => setPending(id)}>{t('groupChat.discard')}</button>
        </div>
      </div>}
      <form className="group-chat-stack" onSubmit={e => { e.preventDefault(); void send() }}>
        {isOwner && <label className="group-chat-field">
          {t('groupChat.mention')}
          <select className="input-sm" value={targetId} onChange={e => setTarget(e.target.value)}>
            <option value="">{t('groupChat.everyone')}</option>
            {ai.map(p => <option key={p.participant_id} value={p.participant_id}>@{p.display_name}</option>)}
          </select>
        </label>}
        <label className="group-chat-field">
          {t('groupChat.message')}
          <textarea className="input-sm" rows={2} maxLength={groupMessageLimit} value={draft} onChange={e => setDraft(e.target.value)} />
        </label>
        <div className="group-chat-actions">
          {isOwner && activeTurn(turn) && <button className="btn-secondary" type="button" disabled={!supported || Boolean(busy) || !turn?.turn_id} onClick={() => void stop()}>{t('groupChat.stop')}</button>}
          <button className="btn-primary" type="submit" disabled={!canSend || !turn || timeline.statusError || !draft.trim() || Boolean(pending)}>{t(busy === 'send' ? 'groupChat.loading' : 'groupChat.send')}</button>
        </div>
      </form>
    </>}
  </section>
}
