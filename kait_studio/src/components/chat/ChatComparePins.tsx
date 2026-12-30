import { useId, useMemo, useRef, useState } from 'react'
import useTranslation, { type en } from '../../locales'
import useStore from '../../stores/useStore'
import { BoardApiError, listBoards, makeBoardIdempotencyKey, pinBoardCompare } from '../viewport/slots/board/boardApi'
import { isEvidenceId, isOwnUnboundBoard } from '../viewport/slots/board/compareEvidence'
import type { BoardSummary } from '../viewport/slots/board/boardTypes'
import { findChatCompareSources } from './chatCompareSource'

const pageSize = 100
type CopyKey = keyof typeof en.compareEvidence
const errorKeys: Partial<Record<string, CopyKey>> = {
  BOARD_REVISION_CONFLICT: 'revisionConflict',
  BOARD_NOT_FOUND: 'destinationUnavailable',
  BOARD_ARCHIVED: 'destinationUnavailable',
  BOARD_COMPARE_DESTINATION_SCOPE: 'destinationUnavailable',
  BOARD_COMPARE_SOURCE_UNAVAILABLE: 'sourceUnavailable',
  BOARD_COMPARE_REF_UNSUPPORTED: 'sourceUnavailable',
  BOARD_COMPARE_BLOCK_MISMATCH: 'sourceMismatch',
  BOARD_COMPARE_ASSET_VERSION_INVALID: 'sourceUnavailable',
  BOARD_COMPARE_SOURCE_STORE_UNAVAILABLE: 'storeUnavailable',
  BOARD_COMPARE_PIN_GONE: 'pinGone',
  BOARD_IDEMPOTENCY_CONFLICT: 'idempotencyConflict',
  BOARD_LIMIT_EXCEEDED: 'boardFull',
}

type CompareSource = ReturnType<typeof findChatCompareSources>[number]
type SourceIds = { sessionId: string; messageId: string }

function PinPicker({ source, ids, userId }: { source: CompareSource; ids: SourceIds; userId: string }) {
  const { t } = useTranslation()
  const selectId = useId()
  const [open, setOpen] = useState(false)
  const [boards, setBoards] = useState<BoardSummary[]>([])
  const [offset, setOffset] = useState<number | null>(0)
  const [selectedId, setSelectedId] = useState('')
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<CopyKey | null>(null)
  const [saved, setSaved] = useState<{ title: string; revision: number } | null>(null)
  const [retry, setRetry] = useState(false)
  const requestBusy = useRef(false)
  // Hold the exact payload on transport/receipt uncertainty. A fresh key here can duplicate a committed pin.
  const attempt = useRef<{ board: BoardSummary; payload: Parameters<typeof pinBoardCompare>[1] } | null>(null)

  const copy = (key: CopyKey, params?: Record<string, string | number>) => t(`compareEvidence.${key}`, params)
  async function load(start: number) {
    if (requestBusy.current || attempt.current) return
    requestBusy.current = true
    setLoading(true)
    setError(null)
    if (start === 0) {
      setSelectedId('')
      setBoards([])
      setOffset(0)
    }
    try {
      const page = await listBoards({ scope: 'user', offset: start })
      const eligible = page.boards.filter(board => board.status === 'active' && isOwnUnboundBoard(board, userId))
      setBoards(previous => start === 0 ? eligible : [...previous, ...eligible.filter(board => !previous.some(item => item.board_id === board.board_id))])
      // The current HTTP route doesn't emit next_cursor (its lookahead is disabled).
      setOffset(page.boards.length === pageSize ? start + pageSize : null)
    } catch {
      setError('loadFailed')
    } finally {
      requestBusy.current = false
      setLoading(false)
    }
  }

  async function submit() {
    const auth = useStore.getState().auth
    if (requestBusy.current || saved || !auth.isAuthenticated || !auth.token || auth.user?.user_id !== userId) return
    if (!attempt.current) {
      const board = boards.find(item => item.board_id === selectedId)
      if (!board || !Number.isSafeInteger(board.current_revision) || board.current_revision < 1) return
      attempt.current = { board, payload: {
        idempotency_key: makeBoardIdempotencyKey('compare-pin'), base_revision: board.current_revision,
        session_id: ids.sessionId, message_id: ids.messageId, block_index: source.blockIndex,
        source_refs: source.sourceRefs,
      } }
    }
    const { board, payload } = attempt.current
    requestBusy.current = true
    setSaving(true)
    setError(null)
    try {
      const receipt = await pinBoardCompare(board.board_id, payload)
      attempt.current = null
      setSaved({ title: board.title, revision: receipt.revision })
    } catch (failure) {
      const { code, status } = failure instanceof BoardApiError ? failure : { code: null, status: null }
      const unknown = (!status || status >= 500) && code !== 'BOARD_COMPARE_SOURCE_STORE_UNAVAILABLE'
      setRetry(unknown)
      if (!unknown) attempt.current = null
      setError(unknown ? 'unconfirmed' : (code && errorKeys[code]) || (status === 401 || status === 403 ? 'notAuthorized' : status === 404 || status === 405 ? 'routeUnavailable' : 'failed'))
      if (!unknown && (code === 'BOARD_REVISION_CONFLICT' || code === 'BOARD_NOT_FOUND' || code === 'BOARD_ARCHIVED' || code === 'BOARD_COMPARE_DESTINATION_SCOPE')) {
        setSelectedId('')
        setBoards([])
        setOffset(0)
      }
    } finally {
      requestBusy.current = false
      setSaving(false)
    }
  }

  const name = copy('pinPair', { left: source.labels[0], right: source.labels[1] })
  const buttonClass = 'rounded border border-ide-border px-2 py-1 text-ide-text hover:border-ide-accent disabled:opacity-50'
  return <div className="grid min-w-0 gap-2 text-sm leading-normal [overflow-wrap:anywhere]">
    {saved ? <p role="status">{copy('saved', saved)}</p> : <>
      <button type="button" className={`${buttonClass} justify-self-start text-start`} aria-expanded={open} disabled={saving || retry} onClick={() => {
        setOpen(!open)
        if (!open) void load(0)
      }}>{name}</button>
      {open && <div className="grid min-w-0 gap-2 rounded border border-ide-border p-2">
        <label htmlFor={selectId}>{copy('destination')}</label>
        <select id={selectId} className="min-w-0 rounded border border-ide-border bg-ide-bg p-1 text-ide-text" value={selectedId}
          disabled={loading || saving || retry || !boards.length} onChange={event => { setSelectedId(event.target.value); setError(null) }}>
          <option value="">{copy('choose')}</option>
          {boards.map(board => <option key={board.board_id} value={board.board_id}>{copy('boardOption', { title: board.title, revision: board.current_revision, id: board.board_id.slice(0, 8) })}</option>)}
        </select>
        {loading ? <p role="status">{copy('loading')}</p> : !boards.length && !error && offset === null ? <p>{copy('empty')}</p> : null}
        {error && <p role="alert">{copy(error)}</p>}
        <div className="flex flex-wrap gap-2">
          <button type="button" className={buttonClass} disabled={!selectedId || loading || saving} onClick={() => void submit()}>{copy(saving ? 'saving' : retry ? 'retry' : 'submit')}</button>
          {!retry && <button type="button" className={buttonClass} disabled={loading || saving} onClick={() => void load(0)}>{copy('reload')}</button>}
          {!retry && offset !== null && offset > 0 && <button type="button" className={buttonClass} disabled={loading || saving} onClick={() => void load(offset)}>{copy('more')}</button>}
        </div>
      </div>}
    </>}
  </div>
}

export default function ChatComparePins({ markdown, sessionId, messageId, chatAiId }: {
  markdown: string; sessionId: string; messageId: string; chatAiId: string
}) {
  const userId = useStore(state => state.auth?.isAuthenticated && state.auth.token ? state.auth.user?.user_id : null)
  const sources = useMemo(() => findChatCompareSources(markdown, chatAiId), [markdown, chatAiId])
  if (!isEvidenceId(userId)) return null
  return sources.map(source => <PinPicker key={JSON.stringify([userId, sessionId, messageId, source.blockIndex, source.sourceRefs, source.labels])}
    source={source} ids={{ sessionId, messageId }} userId={userId} />)
}
