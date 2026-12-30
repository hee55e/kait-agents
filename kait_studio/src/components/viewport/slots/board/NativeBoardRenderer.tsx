import {
  AlertTriangle,
  Check,
  Clock3,
  History,
  ArrowUpRight,
  ImageDown,
  Layers3,
  Loader2,
  Pencil,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Trash2,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { eventBus, SyncTarget } from '../../../../services/eventBus'
import useStore from '../../../../stores/useStore'
import type { ViewportInstance } from '../../../../types/viewport'
import BoardEditorialCanvas from './BoardEditorialCanvas'
import BoardVisualReview, { useVisualReviewCopy } from './BoardVisualReview'
import { listReviewImages, readReview } from './visualReviewModel'
import {
  archiveBoard,
  BoardApiError,
  checkpointBoard,
  createBoard,
  getBoard,
  getBoardContext,
  linkBoardSnapshot,
  listBoardRevisions,
  listBoards,
  makeBoardIdempotencyKey,
  patchBoard,
  selectBoardFrame,
  setBoardView,
  subscribeBoardViewportEvents,
} from './boardApi'
import { BOARD_COPY, useBoardCopy, type BoardCopy } from './boardCopy'
import './boardEditorial.css'
import {
  boardInvalidationRevision,
  createBoardRefreshCoalescer,
  createBoardStreamCursor,
  reduceBoardViewportEvent,
  shouldRefreshBoardFromInvalidation,
  type BoardRefreshCoalescer,
  type BoardStreamCursor,
} from './boardSessionSync'
import {
  legacyProjectionForSurfaceMode,
  resolveBoardSurfaceMode,
} from './boardProjections'
import { captureBoardElement, materializeBoardSnapshot } from './boardSnapshot'
import type {
  BoardAggregate,
  BoardAttachment,
  BoardConflictDetail,
  BoardContextResponse,
  BoardFrame,
  BoardMutationOutcome,
  BoardPatchOperation,
  BoardRelation,
  BoardRevision,
  BoardSummary,
  BoardSurfaceMode,
} from './boardTypes'

interface NativeBoardRendererProps {
  instance: ViewportInstance
  isActive?: boolean
}

type LoadPhase = 'idle' | 'loading' | 'ready' | 'reloading' | 'not-found' | 'error'
type SyncPhase = 'synced' | 'saving' | 'conflict' | 'error' | 'checkpointing' | 'snapshotting'

function nonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message.trim() ? error.message : fallback
}

function formatTimestamp(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

export function composeCheckpointMessage(input: {
  name: string
  changed: string
  openQuestions: string
}, copy: BoardCopy = BOARD_COPY): string {
  const sections = [
    input.name.trim() ? `${copy.checkpointSection} ${input.name.trim()}` : '',
    input.changed.trim() ? `${copy.changedSection}\n${input.changed.trim()}` : '',
    input.openQuestions.trim() ? `${copy.openQuestionsSection}\n${input.openQuestions.trim()}` : '',
  ].filter(Boolean)
  return sections.join('\n\n')
}

function buildBoardChatContextCandidate(
  instanceId: string,
  board: BoardAggregate,
  projection: BoardContextResponse,
) {
  const descriptor = projection.projection_descriptor
  return {
    context_version: 'v1',
    profile: 'turn_context',
    viewport: {
      session_id: instanceId,
      slot_type: 'board',
      viewport_id: instanceId,
    },
    focus_element: {
      element_id: projection.selected_frame_ids[0] ?? board.active_frame_id,
      element_type: 'board_frame',
      attributes: {
        board_id: projection.board_id,
        basis_revision: projection.revision,
        detail: projection.detail,
        selected_frame_ids: [...projection.selected_frame_ids],
      },
    },
    state: {
      board_id: projection.board_id,
      revision: projection.revision,
      title: board.title,
      active_view: board.active_view,
      active_frame_id: board.active_frame_id,
      detail: projection.detail,
      brief: projection.brief,
      frames: projection.frames.map((frame) => ({ ...frame })),
      relations: projection.relations.map((relation) => ({ ...relation })),
      attachments: projection.attachments.map((attachment) => ({ ...attachment })),
      selected_frame_ids: [...projection.selected_frame_ids],
      trust: projection.trust,
      projection_descriptor: { ...descriptor, selected_frame_ids: [...descriptor.selected_frame_ids] },
    },
    attachments: [],
    meta: {
      generated_at: new Date().toISOString(),
      truncated: projection.truncated,
      budget: { ...projection.budget },
      omitted: { ...projection.omitted },
      board_projection_descriptor: { ...descriptor, selected_frame_ids: [...descriptor.selected_frame_ids] },
    },
  }
}

function SyncState({ phase, revision, copy }: { phase: SyncPhase; revision: number; copy: BoardCopy }) {
  const config = phase === 'saving'
    ? { label: copy.saving, icon: Loader2, className: 'board-state-saving' }
    : phase === 'checkpointing'
      ? { label: copy.checkpointing, icon: Loader2, className: 'board-state-saving' }
      : phase === 'snapshotting'
        ? { label: copy.capturingSnapshot, icon: Loader2, className: 'board-state-saving' }
        : phase === 'conflict'
          ? { label: copy.rebaseStatus, icon: ShieldAlert, className: 'board-state-conflict' }
          : phase === 'error'
            ? { label: copy.saveError, icon: AlertTriangle, className: 'board-state-error' }
            : { label: `r${revision} · ${copy.saved}`, icon: Check, className: 'board-state-saved' }
  const Icon = config.icon
  const spinning = phase === 'saving' || phase === 'checkpointing' || phase === 'snapshotting'
  return <span className={`board-sync-state ${config.className}`}><Icon size={12} className={spinning ? 'animate-spin' : undefined} />{config.label}</span>
}


function FieldLabel({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="board-field-label">
      <span>{label}</span>
      <span>{children}</span>
    </label>
  )
}

function BoardLauncher({
  instance,
  boards,
  loading,
  error,
  onReload,
  onOpen,
  onCreate,
  onUpdate,
  onArchive,
  copy,
}: {
  instance: ViewportInstance
  boards: BoardSummary[]
  loading: boolean
  error: string | null
  onReload: () => void
  onOpen: (board: BoardSummary) => void
  onCreate: (input: { title: string; description: string }) => Promise<void>
  onUpdate: (board: BoardSummary, input: { title: string; description: string }) => Promise<void>
  onArchive: (board: BoardSummary) => Promise<void>
  copy: BoardCopy
}) {
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)
  const [editingBoardId, setEditingBoardId] = useState<string | null>(null)
  const [editTitle, setEditTitle] = useState('')
  const [editDescription, setEditDescription] = useState('')
  const [managementBusyId, setManagementBusyId] = useState<string | null>(null)
  const [managementError, setManagementError] = useState<string | null>(null)
  const [archiveTarget, setArchiveTarget] = useState<BoardSummary | null>(null)
  const boundAiId = nonEmptyString(instance.state?.bound_ai_id)
  const createScope = instance.sessionId ? 'session' : boundAiId ? 'ai' : 'user'
  const createScopeKey = instance.sessionId ?? boundAiId

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!title.trim()) return
    setCreating(true)
    setCreateError(null)
    try {
      await onCreate({ title: title.trim(), description: description.trim() })
    } catch (createFailure) {
      setCreateError(errorMessage(createFailure, copy.failedCreateBoard))
      setCreating(false)
    }
  }

  const beginEdit = (board: BoardSummary) => {
    setEditingBoardId(board.board_id)
    setEditTitle(board.title)
    setEditDescription(board.description ?? '')
    setManagementError(null)
  }

  const submitEdit = async (event: React.FormEvent, board: BoardSummary) => {
    event.preventDefault()
    if (!editTitle.trim()) return
    setManagementBusyId(board.board_id)
    setManagementError(null)
    try {
      await onUpdate(board, { title: editTitle.trim(), description: editDescription.trim() })
      setEditingBoardId(null)
    } catch (updateFailure) {
      setManagementError(errorMessage(updateFailure, copy.saveError))
    } finally {
      setManagementBusyId(null)
    }
  }

  const confirmArchive = async () => {
    if (!archiveTarget) return
    setManagementBusyId(archiveTarget.board_id)
    setManagementError(null)
    try {
      await onArchive(archiveTarget)
      setArchiveTarget(null)
      if (editingBoardId === archiveTarget.board_id) setEditingBoardId(null)
    } catch (archiveFailure) {
      setManagementError(errorMessage(archiveFailure, copy.failedArchiveBoard))
    } finally {
      setManagementBusyId(null)
    }
  }

  return (
    <div className="board-editorial-root board-launcher">
      <div className="board-launcher-grid">
        <section className="board-launcher-library">
          <div className="board-launcher-heading">
            <div>
              <h1>{copy.launcherTitle}</h1>
              <p>{copy.launcherDescription}</p>
            </div>
            <button type="button" onClick={onReload} disabled={loading} className="board-button-secondary board-launcher-reload"><RefreshCw size={14} className={loading ? 'animate-spin' : undefined} /> {copy.reload}</button>
          </div>
          <div className="board-launcher-list">
            {loading ? <div className="board-launcher-state"><Loader2 className="animate-spin" size={18} /> {copy.loadingBoards}</div>
              : error ? <div className="board-status-panel board-state-danger"><strong>{copy.boardListUnavailable}</strong><p>{error}</p></div>
                : boards.length === 0 ? <div className="board-launcher-empty"><Layers3 size={20} /><strong>{copy.noBoards}</strong><span>{copy.createHint}</span></div>
                  : boards.map((board) => {
                    const editing = editingBoardId === board.board_id
                    const busy = managementBusyId === board.board_id
                    return (
                      <article key={board.board_id} className="board-launcher-item" data-editing={editing || undefined}>
                        {editing ? (
                          <form className="board-launcher-edit-form" onSubmit={(event) => void submitEdit(event, board)}>
                            <div className="board-launcher-item-meta"><span>{board.scope}</span><span>r{board.current_revision}</span><time>{formatTimestamp(board.updated_at)}</time></div>
                            <FieldLabel label={copy.title}><input aria-label={`${copy.edit}: ${board.title}`} autoFocus value={editTitle} onChange={(event) => setEditTitle(event.target.value)} maxLength={255} required className="board-field" /></FieldLabel>
                            <FieldLabel label={copy.description}><textarea aria-label={`${copy.description}: ${board.title}`} value={editDescription} onChange={(event) => setEditDescription(event.target.value)} className="board-field board-field-textarea" /></FieldLabel>
                            {managementError ? <p role="alert" className="board-state-danger">{managementError}</p> : null}
                            <div className="board-launcher-edit-actions">
                              <button type="button" onClick={() => { setEditingBoardId(null); setManagementError(null) }} disabled={busy} className="board-button-secondary">{copy.cancel}</button>
                              <button type="submit" disabled={busy || !editTitle.trim()} className="board-button-primary">{busy ? <Loader2 size={14} className="animate-spin" /> : null}{copy.save}</button>
                            </div>
                          </form>
                        ) : (
                          <>
                            <button type="button" onClick={() => onOpen(board)} disabled={busy} className="board-launcher-open">
                              <span className="board-launcher-item-copy"><strong>{board.title}</strong><small>{board.description || copy.noDescription}</small></span>
                              <span className="board-launcher-open-cue">{copy.open}<ArrowUpRight size={15} aria-hidden="true" /></span>
                            </button>
                            <div className="board-launcher-item-footer">
                              <div className="board-launcher-item-meta"><span>{board.scope}</span><span>r{board.current_revision}</span><time>{formatTimestamp(board.updated_at)}</time></div>
                              <div className="board-launcher-item-actions">
                                <button type="button" aria-label={`${copy.edit}: ${board.title}`} onClick={() => beginEdit(board)} disabled={busy} className="board-launcher-action"><Pencil size={13} /> {copy.edit}</button>
                                <button type="button" aria-label={`${copy.archive}: ${board.title}`} onClick={() => { setArchiveTarget(board); setManagementError(null) }} disabled={busy} className="board-launcher-action board-launcher-action-danger"><Trash2 size={13} /> {copy.archive}</button>
                              </div>
                            </div>
                          </>
                        )}
                      </article>
                    )
                  })}
          </div>
        </section>
        <aside className="board-launcher-create">
          <h2>{copy.createTitle}</h2>
          <p>{copy.createHint}</p>
          <div className="board-launcher-scope"><span>{copy.scope}</span><strong>{createScope}</strong>{createScopeKey ? <small>{createScopeKey}</small> : null}</div>
          <form className="board-dialog-form" onSubmit={submit}>
            <FieldLabel label={copy.title}><input aria-label={copy.newBoardTitle} autoFocus value={title} onChange={(event) => setTitle(event.target.value)} maxLength={255} required placeholder={copy.newBoardTitle} className="board-field" /><small className="board-field-counter">{title.length}/255</small></FieldLabel>
            <FieldLabel label={copy.description}><textarea aria-label={copy.newBoardDescription} value={description} onChange={(event) => setDescription(event.target.value)} placeholder={copy.newBoardDescription} className="board-field board-field-textarea" /></FieldLabel>
            {createError ? <p role="alert" className="board-state-danger">{createError}</p> : null}
            <button type="submit" disabled={creating || !title.trim()} className="board-button-primary board-launcher-create-action">{creating ? <Loader2 size={15} className="animate-spin" /> : null}{creating ? copy.creating : copy.createAction}</button>
          </form>
        </aside>
      </div>

      {archiveTarget ? (
        <div className="board-modal-scrim" role="presentation" onMouseDown={(event) => { if (event.currentTarget === event.target && managementBusyId !== archiveTarget.board_id) setArchiveTarget(null) }}>
          <section role="alertdialog" aria-modal="true" aria-labelledby="board-archive-title" aria-describedby="board-archive-description" className="board-modal board-archive-dialog">
            <div className="board-archive-icon"><Trash2 size={20} /></div>
            <h2 id="board-archive-title">{copy.archiveConfirmTitle}</h2>
            <p id="board-archive-description">{copy.archiveConfirmDescription}</p>
            <strong className="board-archive-target">{archiveTarget.title}</strong>
            {managementError ? <p role="alert" className="board-state-danger">{managementError}</p> : null}
            <div className="board-dialog-actions">
              <button type="button" onClick={() => setArchiveTarget(null)} disabled={managementBusyId === archiveTarget.board_id} className="board-button-secondary">{copy.cancel}</button>
              <button type="button" onClick={() => void confirmArchive()} disabled={managementBusyId === archiveTarget.board_id} className="board-button-danger">{managementBusyId === archiveTarget.board_id ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}{copy.archiveAction}</button>
            </div>
          </section>
        </div>
      ) : null}
    </div>
  )
}

function CheckpointDialog({
  board,
  submitting,
  onClose,
  onSubmit,
  copy,
}: {
  board: BoardAggregate
  submitting: boolean
  onClose: () => void
  onSubmit: (message: string) => Promise<void>
  copy: BoardCopy
}) {
  const [name, setName] = useState('')
  const [changed, setChanged] = useState('')
  const [openQuestions, setOpenQuestions] = useState('')
  const message = composeCheckpointMessage({ name, changed, openQuestions }, copy)
  const tooLong = message.length > 2_000

  return (
    <div className="board-modal-scrim" role="presentation" onMouseDown={(event) => {
      if (event.currentTarget === event.target) onClose()
    }}>
      <section role="dialog" aria-modal="true" aria-label={copy.checkpointTitle} className="board-modal board-checkpoint-modal">
        <div className="board-modal-header"><div><h2>{copy.checkpointTitle}</h2><p>{board.title} · r{board.current_revision}</p></div><button type="button" onClick={onClose} aria-label={copy.close} className="board-icon-button"><X size={16} /></button></div>
        <div className="board-dialog-form">
          <FieldLabel label={copy.checkpointName}><input autoFocus aria-label={copy.checkpointName} value={name} onChange={(event) => setName(event.target.value)} className="board-field" /></FieldLabel>
          <FieldLabel label={copy.checkpointChanged}><textarea aria-label={copy.checkpointChanged} value={changed} onChange={(event) => setChanged(event.target.value)} className="board-field board-field-textarea" /></FieldLabel>
          <FieldLabel label={copy.checkpointOpen}><textarea aria-label={copy.checkpointOpen} value={openQuestions} onChange={(event) => setOpenQuestions(event.target.value)} className="board-field board-field-textarea" /></FieldLabel>
          <div className="board-checkpoint-preview"><div><span>{copy.checkpointMessage}</span><span className={tooLong ? 'board-state-danger' : undefined}>{message.length}/2000</span></div><pre>{message || '—'}</pre></div>
          {tooLong ? <p role="alert" className="board-state-danger">{copy.checkpointTooLong}</p> : null}
        </div>
        <div className="board-dialog-actions"><button type="button" onClick={onClose} className="board-button-secondary">{copy.cancel}</button><button type="button" onClick={() => void onSubmit(message)} disabled={submitting || tooLong || !message} className="board-button-primary">{submitting ? <Loader2 size={13} className="animate-spin" /> : <Clock3 size={13} />}{copy.createCheckpoint}</button></div>
      </section>
    </div>
  )
}

export default function NativeBoardRenderer({ instance }: NativeBoardRendererProps) {

  const copy = useBoardCopy()
  const updateViewportState = useStore((state) => state.updateViewportState)
  const renameViewport = useStore((state) => state.renameViewport)
  const state = instance.state || {}
  const boardId = nonEmptyString(state.board_id) ?? nonEmptyString(state.boardId)
  const ownerProfileId = nonEmptyString(state.owner_profile_id) ?? nonEmptyString(state.owner_id)
  const boundAiId = nonEmptyString(state.bound_ai_id)
  const readonly = state.readonly === true
  const [boards, setBoards] = useState<BoardSummary[]>([])
  const [launcherLoading, setLauncherLoading] = useState(false)
  const [launcherError, setLauncherError] = useState<string | null>(null)
  const [board, setBoard] = useState<BoardAggregate | null>(null)
  const [loadPhase, setLoadPhase] = useState<LoadPhase>('idle')
  const [loadError, setLoadError] = useState<string | null>(null)
  const [syncPhase, setSyncPhase] = useState<SyncPhase>('synced')
  const [syncMessage, setSyncMessage] = useState<string | null>(null)
  const [surfaceMode, setSurfaceMode] = useState<BoardSurfaceMode>(() => resolveBoardSurfaceMode(state.board_surface_mode, state.board_projection ?? state.initial_view))
  const [selectedFrameId, setSelectedFrameId] = useState<string | null>(null)
  const [titleDraft, setTitleDraft] = useState('')
  const [descriptionDraft, setDescriptionDraft] = useState('')
  const [conflictTitle, setConflictTitle] = useState<string | null>(null)
  const [conflictDetail, setConflictDetail] = useState<BoardConflictDetail | null>(null)
  const [checkpointOpen, setCheckpointOpen] = useState(false)
  const reviewCopy = useVisualReviewCopy()
  const [reviewBoardId, setReviewBoardId] = useState<string | null>(null)
  const reviewPatchInFlight = useRef(false)
  const restoreModeFocus = useRef(false)
  const focusActiveMode = useCallback((button: HTMLButtonElement | null) => {
    if (button && restoreModeFocus.current) {
      restoreModeFocus.current = false
      button.focus()
    }
  }, [])
  const canShowReview = useMemo(() => !!board && (readReview(board).kind === 'ready' || listReviewImages(board).length > 0), [board])
  const [revisionDrawerOpen, setRevisionDrawerOpen] = useState(false)
  const [revisions, setRevisions] = useState<BoardRevision[]>([])
  const [revisionsLoading, setRevisionsLoading] = useState(false)
  const requestSequenceRef = useRef(0)
  const contextSequenceRef = useRef(0)

  const boardRef = useRef<BoardAggregate | null>(null)
  const streamCursorRef = useRef<BoardStreamCursor | null>(null)
  const streamGenerationRef = useRef(0)
  const refreshCoalescerRef = useRef<BoardRefreshCoalescer | null>(null)
  const surfaceModeRef = useRef(surfaceMode)
  const selectedFrameIdRef = useRef<string | null>(selectedFrameId)
  const surfaceMutationSequenceRef = useRef(0)
  const selectionMutationSequenceRef = useRef(0)
  const pendingSurfaceRef = useRef<{ sequence: number; desired: BoardSurfaceMode; previous: BoardSurfaceMode } | null>(null)
  const pendingSelectionRef = useRef<{ sequence: number; desired: string | null; previous: string | null } | null>(null)
  const captureSurfaceRef = useRef<HTMLDivElement>(null)


  useEffect(() => { surfaceModeRef.current = surfaceMode }, [surfaceMode])
  useEffect(() => { selectedFrameIdRef.current = selectedFrameId }, [selectedFrameId])

  const applySurfaceModeLocal = useCallback((mode: BoardSurfaceMode) => {
    surfaceModeRef.current = mode
    setSurfaceMode(mode)
    updateViewportState(instance.id, {
      board_surface_mode: mode,
      board_projection: legacyProjectionForSurfaceMode(mode),
    })
  }, [instance.id, updateViewportState])

  const applySelectedFrameLocal = useCallback((frameId: string | null) => {
    selectedFrameIdRef.current = frameId
    setSelectedFrameId(frameId)
  }, [])

  const applyCanonicalBoard = useCallback((nextBoard: BoardAggregate) => {
    boardRef.current = nextBoard
    streamCursorRef.current = createBoardStreamCursor(nextBoard.board_id, nextBoard.current_revision)
    setBoard(nextBoard)
    setTitleDraft(nextBoard.title)
    setDescriptionDraft(nextBoard.description ?? '')

    const fallbackFrameId = nextBoard.active_frame_id && nextBoard.frames.some((frame) => frame.frame_id === nextBoard.active_frame_id)
      ? nextBoard.active_frame_id
      : nextBoard.frames[0]?.frame_id ?? null
    const pendingSelection = pendingSelectionRef.current
    const nextSelection = instance.sessionId
      ? pendingSelection && (pendingSelection.desired === null || nextBoard.frames.some((frame) => frame.frame_id === pendingSelection.desired))
        ? pendingSelection.desired
        : fallbackFrameId
      : selectedFrameIdRef.current && nextBoard.frames.some((frame) => frame.frame_id === selectedFrameIdRef.current)
        ? selectedFrameIdRef.current
        : fallbackFrameId
    applySelectedFrameLocal(nextSelection)
    if (pendingSelection && nextBoard.active_frame_id === pendingSelection.desired) pendingSelectionRef.current = null

    if (instance.sessionId) {
      const canonicalMode = resolveBoardSurfaceMode(undefined, nextBoard.active_view)
      const pendingSurface = pendingSurfaceRef.current
      const nextMode = pendingSurface?.desired ?? canonicalMode
      if (nextMode !== surfaceModeRef.current) applySurfaceModeLocal(nextMode)
      if (pendingSurface && canonicalMode === pendingSurface.desired) pendingSurfaceRef.current = null
    }

    renameViewport(instance.id, nextBoard.title)
  }, [applySelectedFrameLocal, applySurfaceModeLocal, instance.id, instance.sessionId, renameViewport])

  const loadBoardList = useCallback(async () => {
    setLauncherLoading(true)
    setLauncherError(null)
    try {
      const result = await listBoards()
      setBoards(result.boards)
    } catch (error) {
      setLauncherError(errorMessage(error, copy.failedLoadBoards))
    } finally {
      setLauncherLoading(false)
    }
  }, [copy.failedLoadBoards])

  const loadCanonicalBoard = useCallback(async (options: { recovery?: boolean } = {}) => {
    if (!boardId) return null
    const requestSequence = ++requestSequenceRef.current
    setLoadError(null)
    setLoadPhase((current) => current === 'ready' ? 'reloading' : 'loading')
    try {
      const nextBoard = await getBoard(boardId)
      if (requestSequence !== requestSequenceRef.current) return null
      const cursor = streamCursorRef.current
      const minimumRevision = Math.max(cursor?.currentRevision ?? 0, cursor?.pendingRevision ?? 0)
      if (nextBoard.current_revision < minimumRevision) {
        setLoadPhase(boardRef.current ? 'ready' : 'loading')
        return null
      }
      applyCanonicalBoard(nextBoard)
      setLoadPhase('ready')
      if (options.recovery) setSyncMessage(`${copy.canonicalReloaded} r${nextBoard.current_revision}.`)
      return nextBoard
    } catch (error) {
      if (requestSequence !== requestSequenceRef.current) return null
      const apiError = error instanceof BoardApiError ? error : null
      if (apiError?.status === 404 || apiError?.status === 401 || apiError?.status === 403) {
        boardRef.current = null
        setBoard(null)
        setLoadPhase('not-found')
        setLoadError(copy.boardMissing)
      } else {
        setLoadPhase('error')
        setLoadError(errorMessage(error, copy.failedLoadBoard))
      }
      return null
    }
  }, [applyCanonicalBoard, boardId, copy.boardMissing, copy.canonicalReloaded, copy.failedLoadBoard])

  useEffect(() => {
    if (boardId) void loadCanonicalBoard()
    else void loadBoardList()
  }, [boardId, loadBoardList, loadCanonicalBoard])


  useEffect(() => {
    if (!boardId) {
      streamCursorRef.current = null
      return
    }

    let cancelled = false
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null
    const generation = ++streamGenerationRef.current
    const controller = new AbortController()
    const coalescer = createBoardRefreshCoalescer(async (revision) => {
      if (cancelled || generation !== streamGenerationRef.current) return
      await loadCanonicalBoard({ recovery: revision !== null })
    })
    refreshCoalescerRef.current = coalescer

    const unsubscribeBoard = eventBus.subscribe(SyncTarget.BOARD, (event) => {
      const currentRevision = streamCursorRef.current?.currentRevision ?? boardRef.current?.current_revision ?? 0
      if (shouldRefreshBoardFromInvalidation(event, boardId, currentRevision)) {
        coalescer.schedule(boardInvalidationRevision(event))
      }
    })

    const connect = () => {
      if (!instance.sessionId || cancelled || controller.signal.aborted || generation !== streamGenerationRef.current) return
      void subscribeBoardViewportEvents({
        sessionId: instance.sessionId,
        ownerProfileId,
        boundAiId,
        signal: controller.signal,
        onEvent: (event) => {
          if (cancelled || controller.signal.aborted || generation !== streamGenerationRef.current) return
          const cursor = streamCursorRef.current ?? createBoardStreamCursor(boardId, boardRef.current?.current_revision ?? 0)
          const reduction = reduceBoardViewportEvent(cursor, event)
          streamCursorRef.current = reduction.cursor
          if (reduction.action === 'replace' && reduction.board) {
            applyCanonicalBoard(reduction.board)
            setLoadPhase('ready')
          } else if (reduction.action === 'refresh') {
            coalescer.schedule(reduction.cursor.pendingRevision)
          }
        },
      }).then(() => {
        if (cancelled || controller.signal.aborted || generation !== streamGenerationRef.current) return
        coalescer.schedule(streamCursorRef.current?.pendingRevision)
        reconnectTimer = setTimeout(connect, 1_000)
      }).catch(() => {
        if (cancelled || controller.signal.aborted || generation !== streamGenerationRef.current) return
        coalescer.schedule(streamCursorRef.current?.pendingRevision)
        reconnectTimer = setTimeout(connect, 1_000)
      })
    }

    connect()
    return () => {
      cancelled = true
      streamGenerationRef.current += 1
      if (reconnectTimer !== null) clearTimeout(reconnectTimer)
      controller.abort()
      unsubscribeBoard()
      coalescer.cancel()
      if (refreshCoalescerRef.current === coalescer) refreshCoalescerRef.current = null
    }
  }, [applyCanonicalBoard, boardId, boundAiId, instance.sessionId, loadCanonicalBoard, ownerProfileId])

  useEffect(() => {
    if (!revisionDrawerOpen || !boardId) return
    let cancelled = false
    setRevisionsLoading(true)
    void listBoardRevisions(boardId).then((result) => {
      if (!cancelled) setRevisions(result)
    }).catch((error) => {
      if (!cancelled) setSyncMessage(errorMessage(error, copy.failedLoadRevisionHistory))
    }).finally(() => {
      if (!cancelled) setRevisionsLoading(false)
    })
    return () => { cancelled = true }
  }, [boardId, revisionDrawerOpen, board?.current_revision, copy.failedLoadRevisionHistory])

  useEffect(() => {
    if (!board || !boardId || loadPhase !== 'ready') {
      if (!boardId) updateViewportState(instance.id, { chat_context_candidate: null })
      return
    }
    const requestSequence = ++contextSequenceRef.current
    let cancelled = false
    const detail = selectedFrameId ? 'selected' : board.active_frame_id ? 'active' : 'brief'
    void getBoardContext({
      boardId,
      expectedRevision: board.current_revision,
      detail,
      frameIds: selectedFrameId ? [selectedFrameId] : undefined,
      maxChars: 24_000,
    }).then((contextProjection) => {
      if (cancelled || requestSequence !== contextSequenceRef.current) return
      updateViewportState(instance.id, { chat_context_candidate: buildBoardChatContextCandidate(instance.id, board, contextProjection) })
    }).catch(() => {
      if (cancelled || requestSequence !== contextSequenceRef.current) return
      updateViewportState(instance.id, { chat_context_candidate: null })
    })
    return () => { cancelled = true }
  }, [board, boardId, instance.id, loadPhase, selectedFrameId, updateViewportState])

  const openBoard = useCallback((summary: BoardSummary | BoardAggregate) => {
    const mode = resolveBoardSurfaceMode(undefined, summary.active_view)
    updateViewportState(instance.id, {
      board_id: summary.board_id,
      board_surface_mode: mode,
      board_projection: legacyProjectionForSurfaceMode(mode),
      board_title: summary.title,
    })
    renameViewport(instance.id, summary.title)
  }, [instance.id, renameViewport, updateViewportState])

  const createLauncherBoard = useCallback(async (input: { title: string; description: string }) => {
    const created = await createBoard({
      title: input.title,
      description: input.description || null,
      profile: 'general',
      scope: instance.sessionId ? 'session' : boundAiId ? 'ai' : 'user',
      sessionId: instance.sessionId,
      aiInstanceId: instance.sessionId ? null : boundAiId,
      initialFrames: [],
      settings: {},
    })
    openBoard(created)
  }, [boundAiId, instance.sessionId, openBoard])


  const updateLauncherBoard = useCallback(async (summary: BoardSummary, input: { title: string; description: string }) => {
    const title = input.title.trim()
    const description = input.description.trim() || null
    const operations: BoardPatchOperation[] = []
    if (title !== summary.title) operations.push({ op: 'update', entity: 'board', id: summary.board_id, patch: { title } })
    if (description !== summary.description) operations.push({ op: 'update', entity: 'board', id: summary.board_id, patch: { description } })
    if (operations.length === 0) return
    await patchBoard({
      boardId: summary.board_id,
      baseRevision: summary.current_revision,
      operations,
      message: 'Update Board details from Studio library',
    })
    await loadBoardList()
  }, [loadBoardList])

  const archiveLauncherBoard = useCallback(async (summary: BoardSummary) => {
    await archiveBoard({ boardId: summary.board_id, baseRevision: summary.current_revision })
    await loadBoardList()
  }, [loadBoardList])

  const selectSurfaceMode = useCallback((mode: BoardSurfaceMode) => {
    const previous = surfaceModeRef.current
    if (mode === previous) return
    applySurfaceModeLocal(mode)
    if (!instance.sessionId || !boardId || !boardRef.current) return

    const sequence = ++surfaceMutationSequenceRef.current
    pendingSurfaceRef.current = { sequence, desired: mode, previous }
    const baseRevision = boardRef.current.current_revision
    void setBoardView({
      sessionId: instance.sessionId,
      boardId,
      baseRevision,
      view: legacyProjectionForSurfaceMode(mode),
      idempotencyKey: makeBoardIdempotencyKey('set-view'),
      ownerProfileId,
      boundAiId,
    }).then((receipt) => {
      if (sequence !== surfaceMutationSequenceRef.current) return
      const cursor = streamCursorRef.current ?? createBoardStreamCursor(boardId, baseRevision)
      streamCursorRef.current = receipt.revision > cursor.currentRevision
        ? { ...cursor, pendingRevision: Math.max(cursor.pendingRevision ?? 0, receipt.revision) }
        : cursor
    }).catch((error) => {
      if (sequence !== surfaceMutationSequenceRef.current || pendingSurfaceRef.current?.sequence !== sequence) return
      pendingSurfaceRef.current = null
      applySurfaceModeLocal(previous)
      setSyncMessage(errorMessage(error, copy.saveError))
      if (error instanceof BoardApiError && error.status === 409) void loadCanonicalBoard({ recovery: true })
    })
  }, [applySurfaceModeLocal, boardId, boundAiId, copy.saveError, instance.sessionId, loadCanonicalBoard, ownerProfileId])

  const selectFrame = useCallback((frameId: string) => {
    const previous = selectedFrameIdRef.current
    if (frameId === previous) return
    applySelectedFrameLocal(frameId)
    if (!instance.sessionId || !boardId || !boardRef.current) return

    const sequence = ++selectionMutationSequenceRef.current
    pendingSelectionRef.current = { sequence, desired: frameId, previous }
    const baseRevision = boardRef.current.current_revision
    void selectBoardFrame({
      sessionId: instance.sessionId,
      boardId,
      baseRevision,
      frameId,
      idempotencyKey: makeBoardIdempotencyKey('select-frame'),
      ownerProfileId,
      boundAiId,
    }).then((receipt) => {
      if (sequence !== selectionMutationSequenceRef.current) return
      const cursor = streamCursorRef.current ?? createBoardStreamCursor(boardId, baseRevision)
      streamCursorRef.current = receipt.revision > cursor.currentRevision
        ? { ...cursor, pendingRevision: Math.max(cursor.pendingRevision ?? 0, receipt.revision) }
        : cursor
    }).catch((error) => {
      if (sequence !== selectionMutationSequenceRef.current || pendingSelectionRef.current?.sequence !== sequence) return
      pendingSelectionRef.current = null
      applySelectedFrameLocal(previous)
      setSyncMessage(errorMessage(error, copy.saveError))
      if (error instanceof BoardApiError && error.status === 409) void loadCanonicalBoard({ recovery: true })
    })
  }, [applySelectedFrameLocal, boardId, boundAiId, copy.saveError, instance.sessionId, loadCanonicalBoard, ownerProfileId])

  const runPatch = useCallback(async (operations: BoardPatchOperation[], message: string): Promise<BoardMutationOutcome> => {
    if (!board || !boardId || readonly || (syncPhase !== 'synced' && syncPhase !== 'conflict')) return 'error'
    setSyncPhase('saving')
    setSyncMessage(copy.saving)
    setConflictDetail(null)
    try {
      await patchBoard({
        sessionId: instance.sessionId,
        boardId,
        baseRevision: board.current_revision,
        operations,
        message,
      })
      setSyncPhase('synced')
      setSyncMessage(copy.savedReloading)
      await loadCanonicalBoard({ recovery: true })
      return 'saved'
    } catch (error) {
      const apiError = error instanceof BoardApiError ? error : null
      if (apiError?.status === 409) {
        setSyncPhase('conflict')
        setConflictDetail(apiError.conflict)
        await loadCanonicalBoard({ recovery: true })
        setSyncPhase('conflict')
        setSyncMessage(copy.mutationConflict)
        return 'conflict'
      }
      setSyncPhase('error')
      setSyncMessage(errorMessage(error, copy.saveError))
      return 'error'
    }
  }, [board, boardId, copy.mutationConflict, copy.saveError, copy.savedReloading, copy.saving, instance.sessionId, loadCanonicalBoard, readonly, syncPhase])

  const patchVisualReview = useCallback(async (operation: BoardPatchOperation, message: string, basisRevision: number): Promise<BoardMutationOutcome> => {
    if (reviewPatchInFlight.current || loadPhase !== 'ready' || boardRef.current?.current_revision !== basisRevision) return 'conflict'
    reviewPatchInFlight.current = true
    try {
      return await runPatch([operation], message)
    } finally {
      reviewPatchInFlight.current = false
    }
  }, [loadPhase, runPatch])
  const commitTitle = useCallback(async (requestedTitle = titleDraft) => {
    if (!board || readonly || syncPhase !== 'synced') return
    const nextTitle = requestedTitle.trim()
    if (!nextTitle || nextTitle === board.title) return
    setConflictTitle(null)
    const outcome = await runPatch([{ op: 'update', entity: 'board', id: board.board_id, patch: { title: nextTitle } }], 'Rename Board from Studio')
    if (outcome === 'conflict') setConflictTitle(nextTitle)
    if (outcome === 'error') setTitleDraft(board.title)
  }, [board, readonly, runPatch, syncPhase, titleDraft])

  const commitDescription = useCallback(async () => {
    if (!board || readonly || syncPhase !== 'synced') return
    const nextDescription = descriptionDraft.trim() || null
    if (nextDescription === board.description) return
    const outcome = await runPatch([{ op: 'update', entity: 'board', id: board.board_id, patch: { description: nextDescription } }], 'Update Board description from Studio')
    if (outcome === 'error') setDescriptionDraft(board.description ?? '')
  }, [board, descriptionDraft, readonly, runPatch, syncPhase])

  const retryConflictTitle = useCallback(async () => {
    if (!board || !boardId || !conflictTitle || readonly || syncPhase !== 'conflict') return
    const nextTitle = conflictTitle.trim()
    if (!nextTitle) return
    setSyncPhase('saving')
    setSyncMessage(copy.saving)
    setConflictDetail(null)
    try {
      await patchBoard({
        sessionId: instance.sessionId,
        boardId,
        baseRevision: board.current_revision,
        operations: [{ op: 'update', entity: 'board', id: board.board_id, patch: { title: nextTitle } }],
        message: 'Rename Board from Studio after explicit rebase',
      })
      setConflictTitle(null)
      setSyncPhase('synced')
      setSyncMessage(copy.savedRebasedTitleReloading)
      await loadCanonicalBoard({ recovery: true })
    } catch (error) {
      const apiError = error instanceof BoardApiError ? error : null
      if (apiError?.status === 409) {
        setSyncPhase('conflict')
        setConflictDetail(apiError.conflict)
        await loadCanonicalBoard({ recovery: true })
        setSyncPhase('conflict')
        setSyncMessage(copy.mutationConflict)
      } else {
        setSyncPhase('error')
        setSyncMessage(errorMessage(error, copy.saveError))
      }
    }
  }, [board, boardId, conflictTitle, copy.mutationConflict, copy.saveError, copy.savedRebasedTitleReloading, copy.saving, instance.sessionId, loadCanonicalBoard, readonly, syncPhase])

  const saveFrame = useCallback((frame: BoardFrame, patch: Record<string, unknown>) => runPatch([{
    op: 'update',
    entity: 'frame',
    id: frame.frame_id,
    patch,
    if_entity_revision: frame.entity_revision,
  }], `Update Frame ${frame.frame_id} from Studio`), [runPatch])

  const deleteFrame = useCallback((frame: BoardFrame) => runPatch([{
    op: 'remove',
    entity: 'frame',
    id: frame.frame_id,
    if_entity_revision: frame.entity_revision,
  }], `Remove Frame ${frame.frame_id} from Studio`), [runPatch])

  const addFrame = useCallback((value: Record<string, unknown>) => runPatch([{ op: 'add', entity: 'frame', value }], 'Add Frame from Studio'), [runPatch])
  const addRelation = useCallback((value: Record<string, unknown>) => runPatch([{ op: 'add', entity: 'relation', value }], 'Add Relation from Studio'), [runPatch])
  const updateRelation = useCallback((relation: BoardRelation, patch: Record<string, unknown>) => runPatch([{ op: 'update', entity: 'relation', id: relation.relation_id, patch }], `Update Relation ${relation.relation_id} from Studio`), [runPatch])
  const deleteRelation = useCallback((relation: BoardRelation) => runPatch([{ op: 'remove', entity: 'relation', id: relation.relation_id }], `Remove Relation ${relation.relation_id} from Studio`), [runPatch])
  const linkAttachment = useCallback((value: Record<string, unknown>) => runPatch([{ op: 'link', entity: 'attachment', value }], 'Link Board evidence or reference from Studio'), [runPatch])
  const updateAttachment = useCallback((attachment: BoardAttachment, patch: Record<string, unknown>) => runPatch([{ op: 'update', entity: 'attachment', id: attachment.attachment_id, patch }], `Update Attachment ${attachment.attachment_id} from Studio`), [runPatch])
  const unlinkAttachment = useCallback((attachment: BoardAttachment) => runPatch([{ op: 'unlink', entity: 'attachment', id: attachment.attachment_id }], `Unlink Attachment ${attachment.attachment_id} from Studio`), [runPatch])

  const createCheckpoint = useCallback(async (message: string) => {
    if (!board || !boardId || readonly || syncPhase !== 'synced') return
    setSyncPhase('checkpointing')
    setSyncMessage(copy.checkpointing)
    setConflictDetail(null)
    try {
      await checkpointBoard({ sessionId: instance.sessionId, boardId, baseRevision: board.current_revision, message })
      setSyncPhase('synced')
      setSyncMessage(copy.checkpointCommittedReloading)
      await loadCanonicalBoard({ recovery: true })
      setCheckpointOpen(false)
      setRevisionDrawerOpen(true)
    } catch (error) {
      const apiError = error instanceof BoardApiError ? error : null
      if (apiError?.status === 409) {
        setSyncPhase('conflict')
        setConflictDetail(apiError.conflict)
        await loadCanonicalBoard({ recovery: true })
        setSyncPhase('conflict')
        setSyncMessage(copy.mutationConflict)
      } else {
        setSyncPhase('error')
        setSyncMessage(errorMessage(error, copy.failedCreateCheckpoint))
      }
    }
  }, [board, boardId, copy.checkpointCommittedReloading, copy.checkpointing, copy.failedCreateCheckpoint, copy.mutationConflict, instance.sessionId, loadCanonicalBoard, readonly, syncPhase])

  const captureSnapshot = useCallback(async () => {
    if (!board || !boardId || readonly || !captureSurfaceRef.current || syncPhase !== 'synced') return
    const capturedRevision = board.current_revision
    const capturedSurfaceMode = surfaceMode
    const capturedProjection = legacyProjectionForSurfaceMode(capturedSurfaceMode)
    const capturedBoardTitle = board.title
    setSyncPhase('snapshotting')
    setSyncMessage(copy.capturingSnapshot)
    setConflictDetail(null)
    try {
      const capture = await captureBoardElement(captureSurfaceRef.current)
      const materialized = await materializeBoardSnapshot({
        blob: capture.blob,
        boardId,
        boardTitle: capturedBoardTitle,
        capturedRevision,
        projection: capturedProjection,
        aiInstanceId: board.ai_instance_id,
        width: capture.width,
        height: capture.height,
      })
      const provenance = {
        provenance_contract: 'native_board_visual_snapshot.v1',
        capture_owner: 'kait_studio.native_board',
        gallery_asset_id: materialized.assetId,
        captured_projection: capturedProjection,
        captured_surface_mode: capturedSurfaceMode,
        captured_board_title: capturedBoardTitle,
        width: materialized.width,
        height: materialized.height,
        byte_size: materialized.byteSize,
        viewport_id: instance.id,
      }
      try {
        await linkBoardSnapshot({
          boardId,
          baseRevision: capturedRevision,
          assetRef: materialized.assetRef,
          capturedRevision,
          mediaType: materialized.mediaType,
          metadata: provenance,
        })
      } catch (linkError) {
        const apiError = linkError instanceof BoardApiError ? linkError : null
        if (apiError?.status !== 409) throw linkError
        setConflictDetail(apiError.conflict)
        const latestBoard = await loadCanonicalBoard({ recovery: true })
        if (!latestBoard) throw linkError
        setSyncPhase('snapshotting')
        setSyncMessage(copy.snapshotRelinking)
        await linkBoardSnapshot({
          boardId,
          baseRevision: latestBoard.current_revision,
          assetRef: materialized.assetRef,
          capturedRevision,
          mediaType: materialized.mediaType,
          metadata: { ...provenance, linked_after_revision_conflict: true },
        })
      }
      setSyncPhase('synced')
      setConflictDetail(null)
      setSyncMessage(copy.snapshotLinkedReloading)
      await loadCanonicalBoard({ recovery: true })
      setRevisionDrawerOpen(true)
    } catch (error) {
      const apiError = error instanceof BoardApiError ? error : null
      if (apiError?.status === 409) {
        setSyncPhase('conflict')
        setConflictDetail(apiError.conflict)
        setSyncMessage(copy.snapshotRelinkConflict)
      } else {
        setSyncPhase('error')
        setSyncMessage(errorMessage(error, copy.failedSnapshot))
      }
    }
  }, [board, boardId, copy.capturingSnapshot, copy.failedSnapshot, copy.snapshotLinkedReloading, copy.snapshotRelinking, copy.snapshotRelinkConflict, instance.id, loadCanonicalBoard, readonly, surfaceMode, syncPhase])

  if (!boardId) {
    return <BoardLauncher instance={instance} boards={boards} loading={launcherLoading} error={launcherError} onReload={() => void loadBoardList()} onOpen={openBoard} onCreate={createLauncherBoard} onUpdate={updateLauncherBoard} onArchive={archiveLauncherBoard} copy={copy} />
  }

  if ((loadPhase === 'loading' || loadPhase === 'idle') && !board) return <div className="board-editorial-root board-load-state"><Loader2 className="animate-spin" size={18} /> {copy.loadingBoard}</div>

  if (loadPhase === 'not-found' && !board) {
    return (
      <div className="board-editorial-root board-load-state">
        <section className="board-load-panel board-state-warning">
          <ShieldAlert className="board-load-icon" size={28} />
          <h2>{copy.boardUnavailable}</h2>
          <p>{loadError}</p>
          <div className="board-load-actions">
            <button type="button" onClick={() => void loadCanonicalBoard()} className="board-button-secondary">{copy.tryAgain}</button>
            <button type="button" onClick={() => updateViewportState(instance.id, { board_id: null })} className="board-button-primary">{copy.chooseAnother}</button>
          </div>
        </section>
      </div>
    )
  }

  if (loadPhase === 'error' && !board) {
    return (
      <div className="board-editorial-root board-load-state">
        <section className="board-load-panel board-state-danger">
          <AlertTriangle className="board-load-icon" size={28} />
          <h2>{copy.boardLoadFailed}</h2>
          <p>{loadError}</p>
          <div className="board-load-actions">
            <button type="button" onClick={() => void loadCanonicalBoard()} className="board-button-secondary"><RefreshCw size={14} /> {copy.reload}</button>
          </div>
        </section>
      </div>
    )
  }

  if (!board) return null
  const mutationBusy = syncPhase !== 'synced' && syncPhase !== 'conflict'
  const reviewing = reviewBoardId === board.board_id
  const boardHeader = (
    <header className="board-native-header">
      <div className="board-native-header-row">
        <div className="board-native-identity">
          <div className="board-native-meta"><Layers3 size={13} /><span>{board.scope} {copy.boardMode}</span><span>·</span><span>{board.profile}</span>{readonly ? <span className="board-readonly-pill">{copy.readonly}</span> : null}</div>
          <input aria-label={copy.boardTitle} readOnly={readonly} disabled={mutationBusy} value={titleDraft} onChange={(event) => setTitleDraft(event.target.value)} onBlur={() => void commitTitle()} onKeyDown={(event) => {
            event.stopPropagation()
            if (event.key === 'Enter') { event.preventDefault(); void commitTitle() }
            if (event.key === 'Escape') setTitleDraft(board.title)
          }} className="board-board-title" maxLength={255} />
          <textarea aria-label={copy.boardDescription} readOnly={readonly} disabled={mutationBusy} value={descriptionDraft} onChange={(event) => setDescriptionDraft(event.target.value)} onBlur={() => void commitDescription()} className="board-board-description" placeholder={copy.noDescription} />
        </div>
        <div className="board-native-actions" data-html2canvas-ignore="true">
          <SyncState phase={syncPhase} revision={board.current_revision} copy={copy} />
          <div className="board-mode-segment" aria-label={copy.authoringProjection}>
            <button type="button" aria-current={!reviewing && surfaceMode === 'board' ? 'page' : undefined} data-active={!reviewing && surfaceMode === 'board'} ref={!reviewing && surfaceMode === 'board' ? focusActiveMode : undefined} onClick={() => { restoreModeFocus.current = reviewing; setReviewBoardId(null); selectSurfaceMode('board') }}>{copy.boardMode}</button>
            <button type="button" aria-current={!reviewing && surfaceMode === 'outline' ? 'page' : undefined} data-active={!reviewing && surfaceMode === 'outline'} ref={!reviewing && surfaceMode === 'outline' ? focusActiveMode : undefined} onClick={() => { restoreModeFocus.current = reviewing; setReviewBoardId(null); selectSurfaceMode('outline') }}>{copy.outlineMode}</button>
            {canShowReview || reviewing ? <button type="button" aria-current={reviewing ? 'page' : undefined} data-active={reviewing} ref={reviewing ? focusActiveMode : undefined} onClick={() => { restoreModeFocus.current = !reviewing; setReviewBoardId(board.board_id) }}>{reviewCopy.title}</button> : null}
          </div>
          <button type="button" onClick={async () => {
            const next = await loadCanonicalBoard({ recovery: true })
            if (next && reviewing && syncPhase === 'error') setSyncPhase('synced')
          }} disabled={loadPhase === 'reloading' || (reviewing && syncPhase !== 'error' && mutationBusy)} className="board-icon-button board-header-icon" aria-label={copy.reload}><RefreshCw size={15} className={loadPhase === 'reloading' ? 'animate-spin' : undefined} /></button>
          {!readonly && !reviewing ? <button type="button" onClick={() => void captureSnapshot()} disabled={mutationBusy || loadPhase !== 'ready'} className="board-button-secondary board-toolbar-action" aria-label={copy.snapshot}><ImageDown size={14} /> <span>{copy.snapshot}</span></button> : null}
          <button type="button" onClick={() => setCheckpointOpen(true)} disabled={readonly || mutationBusy} className="board-button-secondary board-toolbar-action" aria-label={copy.checkpoint}><Clock3 size={14} /> <span>{copy.checkpoint}</span></button>
          <button type="button" onClick={() => setRevisionDrawerOpen(true)} className="board-button-secondary board-toolbar-action" aria-label={copy.history}><History size={14} /> <span>{copy.history}</span></button>
        </div>
      </div>
      {syncMessage ? <div className={`board-native-status ${syncPhase === 'conflict' ? 'board-state-conflict' : syncPhase === 'error' ? 'board-state-error' : ''}`} role="status"><span>{syncMessage}</span>{syncPhase === 'conflict' && conflictTitle ? <button type="button" onClick={retryConflictTitle} className="board-conflict-retry"><RotateCcw size={12} /> {copy.retryOnRevision} r{board.current_revision}</button> : null}</div> : null}
      {conflictDetail?.changed_entities?.length ? <div className="board-conflict-changes">{copy.changedElsewhere}: {conflictDetail.changed_entities.join(', ')}</div> : null}
    </header>
  )

  return (
    <div
      ref={captureSurfaceRef}
      className="board-editorial-root board-native-root"
      data-board-review-available={canShowReview || reviewing || undefined}
      role={reviewing ? 'region' : 'application'}
      aria-label={`${copy.nativeBoardAriaPrefix}: ${board.title}, ${reviewing ? reviewCopy.title : surfaceMode === 'outline' ? copy.outlineMode : copy.boardMode}`}
      onPointerDown={(event) => event.stopPropagation()}
      onKeyDown={(event) => {
        if (event.key === 'Delete' || event.key === 'Backspace' || ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'z')) event.stopPropagation()
      }}
    >
      {reviewing ? <>
        {boardHeader}
        <BoardVisualReview key={board.board_id} board={board} readonly={readonly || board.status === 'archived'}
          busy={mutationBusy || loadPhase !== 'ready'} onPatch={patchVisualReview} />
      </> : <BoardEditorialCanvas
        header={boardHeader}
        board={board}
        surfaceMode={surfaceMode}
        selectedFrameId={selectedFrameId}
        readonly={readonly}
        busy={mutationBusy}
        onSelectFrame={selectFrame}
        onOpenHistory={() => setRevisionDrawerOpen(true)}
        onSaveFrame={saveFrame}
        onDeleteFrame={deleteFrame}
        onAddFrame={addFrame}
        onAddRelation={addRelation}
        onUpdateRelation={updateRelation}
        onDeleteRelation={deleteRelation}
        onLinkAttachment={linkAttachment}
        onUpdateAttachment={updateAttachment}
        onUnlinkAttachment={unlinkAttachment}
      />}

      {checkpointOpen ? <CheckpointDialog board={board} submitting={syncPhase === 'checkpointing'} onClose={() => setCheckpointOpen(false)} onSubmit={createCheckpoint} copy={copy} /> : null}

      {revisionDrawerOpen ? (
        <section data-html2canvas-ignore="true" className="board-revision-drawer" role="region" aria-label={copy.boardRevisionHistory}>
          <div className="board-revision-header"><div><strong>{copy.revisionHistory}</strong><p>{copy.revisionHistoryDescription}</p></div><button type="button" onClick={() => setRevisionDrawerOpen(false)} className="board-button-secondary">{copy.close}</button></div>
          <div className="board-revision-list">
            {revisionsLoading ? <div className="board-revision-empty"><Loader2 size={14} className="animate-spin" /> {copy.loadingHistory}</div>
              : revisions.length === 0 ? <div className="board-revision-empty">{copy.noHistory}</div>
                : revisions.map((revision) => (
                  <article key={revision.revision_id} className="board-revision-row">
                    <div>{revision.message || copy.noRevisionMessage}</div>
                    <footer><span>r{revision.revision_number} · {revision.action} · {revision.revision_kind} · {revision.actor_type}</span><time>{formatTimestamp(revision.created_at)}</time></footer>
                  </article>
                ))}
          </div>
        </section>
      ) : null}
    </div>
  )
}
