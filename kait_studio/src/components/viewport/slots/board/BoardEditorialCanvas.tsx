import BoardCompareEvidence from './BoardCompareEvidence'
import { CHAT_COMPARE_EVIDENCE } from './compareEvidence'
import {
  AlertTriangle,
  ArrowUpRight,
  CircleHelp,
  FileQuestion,
  Grip,
  History,
  Link2,
  ListTree,
  Maximize2,
  Minus,
  Paperclip,
  Pencil,
  Plus,
  Save,
  Trash2,
  Unlink,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { useBoardCopy } from './boardCopy'
import {
  frameDisplaySummary,
  relationSentenceParts,
  sortBoardFrames,
} from './boardProjections'
import type {
  BoardAggregate,
  BoardAttachment,
  BoardFrame,
  BoardMutationOutcome,
  BoardRelation,
  BoardSurfaceMode,
} from './boardTypes'
import {
  BOARD_ATTACHMENT_KINDS,
  BOARD_ATTACHMENT_ROLES,
  BOARD_FRAME_TYPES,
  BOARD_RELATION_TYPES,
} from './boardTypes'

interface BoardEditorialCanvasProps {
  board: BoardAggregate
  surfaceMode: BoardSurfaceMode
  selectedFrameId: string | null
  readonly: boolean
  busy: boolean

  header: React.ReactNode
  onSelectFrame: (frameId: string) => void
  onOpenHistory: () => void
  onSaveFrame: (frame: BoardFrame, patch: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onDeleteFrame: (frame: BoardFrame) => Promise<BoardMutationOutcome>
  onAddFrame: (value: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onAddRelation: (value: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onUpdateRelation: (relation: BoardRelation, patch: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onDeleteRelation: (relation: BoardRelation) => Promise<BoardMutationOutcome>
  onLinkAttachment: (value: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onUpdateAttachment: (attachment: BoardAttachment, patch: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onUnlinkAttachment: (attachment: BoardAttachment) => Promise<BoardMutationOutcome>
}

type StructureFilter = 'all' | 'current' | 'tentative' | 'questions' | 'evidence' | 'unplaced'
type FrameSavePhase = 'idle' | 'saving' | 'saved' | 'conflict' | 'error'

interface FrameRect {
  x: number
  y: number
  width: number
  height: number
  explicit: boolean
}

const DEFAULT_FRAME_WIDTH = 248
const DEFAULT_FRAME_HEIGHT = 178
const CANVAS_MIN_WIDTH = 720
const CANVAS_MIN_HEIGHT = 480
const MIN_FIT_SCALE = 0.8

function humanize(value: string): string {
  return value.replaceAll('_', ' ')
}

function formatTimestamp(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function finiteNumber(...values: unknown[]): number | null {
  for (const value of values) {
    if (typeof value === 'number' && Number.isFinite(value)) return value
    if (typeof value === 'string' && value.trim()) {
      const parsed = Number(value)
      if (Number.isFinite(parsed)) return parsed
    }
  }
  return null
}

function resolveFrameRect(frame: BoardFrame, index: number): FrameRect {
  const layout = frame.layout ?? {}
  const position = asRecord(layout.position)
  const size = asRecord(layout.size)
  const bounds = asRecord(layout.bounds)
  const x = finiteNumber(layout.x, layout.left, position?.x, position?.left, bounds?.x, bounds?.left)
  const y = finiteNumber(layout.y, layout.top, position?.y, position?.top, bounds?.y, bounds?.top)
  const width = finiteNumber(layout.width, layout.w, size?.width, size?.w, bounds?.width, bounds?.w)
  const height = finiteNumber(layout.height, layout.h, size?.height, size?.h, bounds?.height, bounds?.h)
  const column = index % 3
  const row = Math.floor(index / 3)
  return {
    x: Math.max(28, Math.round(x ?? 64 + column * 322)),
    y: Math.max(112, Math.round(y ?? 126 + row * 226)),
    width: Math.min(340, Math.max(214, Math.round(width ?? DEFAULT_FRAME_WIDTH))),
    height: Math.min(280, Math.max(150, Math.round(height ?? DEFAULT_FRAME_HEIGHT))),
    explicit: x !== null && y !== null,
  }
}

function isTentative(frame: BoardFrame): boolean {
  const status = frame.status.toLowerCase()
  return status.includes('tentative') || status.includes('draft') || status.includes('proposed')
}

function hasExplicitPosition(frame: BoardFrame): boolean {
  return resolveFrameRect(frame, 0).explicit
}

function filterFrames(board: BoardAggregate, filter: StructureFilter): BoardFrame[] {
  const evidenceFrameIds = new Set(board.attachments.flatMap((attachment) => attachment.frame_id ? [attachment.frame_id] : []))
  const frames = sortBoardFrames(board.frames)
  if (filter === 'current') return frames.filter((frame) => !isTentative(frame) && frame.frame_type !== 'question')
  if (filter === 'tentative') return frames.filter(isTentative)
  if (filter === 'questions') return frames.filter((frame) => frame.frame_type === 'question' || frame.custom_type?.toLowerCase().includes('question'))
  if (filter === 'evidence') return frames.filter((frame) => frame.frame_type === 'source' || frame.frame_type === 'observed_result' || evidenceFrameIds.has(frame.frame_id))
  if (filter === 'unplaced') return frames.filter((frame) => !hasExplicitPosition(frame))
  return frames
}

function frameMaterial(frame: BoardFrame): string {
  if (frame.frame_type === 'question') return 'question'
  if (isTentative(frame) || frame.frame_type === 'decision') return 'tentative'
  if (frame.frame_type === 'observed_result' || frame.frame_type === 'expected_result') return 'result'
  if (frame.frame_type === 'source') return 'source'
  return 'current'
}

function relationPath(source: FrameRect, target: FrameRect): { d: string; labelX: number; labelY: number } {
  const sourceIsLeft = source.x <= target.x
  const startX = sourceIsLeft ? source.x + source.width : source.x
  const endX = sourceIsLeft ? target.x : target.x + target.width
  const startY = source.y + source.height / 2
  const endY = target.y + target.height / 2
  const bend = Math.max(58, Math.abs(endX - startX) * 0.42)
  const controlA = sourceIsLeft ? startX + bend : startX - bend
  const controlB = sourceIsLeft ? endX - bend : endX + bend
  return {
    d: `M ${startX} ${startY} C ${controlA} ${startY}, ${controlB} ${endY}, ${endX} ${endY}`,
    labelX: (startX + endX) / 2,
    labelY: (startY + endY) / 2,
  }
}

function defaultNewFrameLayout(frameCount: number): Record<string, unknown> {
  const column = frameCount % 3
  const row = Math.floor(frameCount / 3)
  return {
    x: 64 + column * 322,
    y: 126 + row * 226,
    width: DEFAULT_FRAME_WIDTH,
    height: DEFAULT_FRAME_HEIGHT,
  }
}

function ModalShell({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  const copy = useBoardCopy()
  return (
    <div className="board-modal-scrim" role="presentation" onMouseDown={(event) => {
      if (event.currentTarget === event.target) onClose()
    }}>
      <section role="dialog" aria-modal="true" aria-label={title} className="board-modal">
        <div className="board-modal-header">
          <h2>{title}</h2>
          <button type="button" onClick={onClose} aria-label={copy.close} className="board-icon-button">
            <X size={16} />
          </button>
        </div>
        {children}
      </section>
    </div>
  )
}

function FieldLabel({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="board-field-label">
      <span>{label}</span>
      <span>{children}</span>
    </label>
  )
}

const inputClass = 'board-field'

function AddFrameDialog({ board, onClose, onSubmit }: {
  board: BoardAggregate
  onClose: () => void
  onSubmit: (value: Record<string, unknown>) => Promise<BoardMutationOutcome>
}) {
  const copy = useBoardCopy()
  const [title, setTitle] = useState('')
  const [summary, setSummary] = useState('')
  const [frameType, setFrameType] = useState('note')
  const [customType, setCustomType] = useState('')
  const [status, setStatus] = useState('active')
  const [parentFrameId, setParentFrameId] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    const normalizedTitle = title.trim()
    if (!normalizedTitle || (frameType === 'custom' && !customType.trim())) return
    setSubmitting(true)
    setError(null)
    const outcome = await onSubmit({
      parent_frame_id: parentFrameId || null,
      frame_type: frameType,
      custom_type: frameType === 'custom' ? customType.trim() : null,
      title: normalizedTitle,
      summary: summary.trim() || null,
      content: {},
      layout: defaultNewFrameLayout(board.frames.length),
      order_key: null,
      status: status.trim() || 'active',
    })
    setSubmitting(false)
    if (outcome === 'saved') onClose()
    else setError(outcome === 'conflict' ? copy.rebaseRequired : copy.saveError)
  }

  return (
    <ModalShell title={copy.addFrame} onClose={onClose}>
      <form className="board-dialog-form" onSubmit={submit}>
        <FieldLabel label={copy.title}>
          <input autoFocus className={inputClass} value={title} onChange={(event) => setTitle(event.target.value)} maxLength={255} required />
        </FieldLabel>
        <FieldLabel label={copy.summary}>
          <textarea className={`${inputClass} board-field-textarea`} value={summary} onChange={(event) => setSummary(event.target.value)} />
        </FieldLabel>
        <div className="board-field-grid">
          <FieldLabel label={copy.type}>
            <select className={inputClass} value={frameType} onChange={(event) => setFrameType(event.target.value)}>
              {BOARD_FRAME_TYPES.map((type) => <option key={type} value={type}>{humanize(type)}</option>)}
            </select>
          </FieldLabel>
          <FieldLabel label={copy.status}>
            <input className={inputClass} value={status} onChange={(event) => setStatus(event.target.value)} maxLength={30} />
          </FieldLabel>
        </div>
        {frameType === 'custom' ? (
          <FieldLabel label={copy.customType}>
            <input className={inputClass} value={customType} onChange={(event) => setCustomType(event.target.value)} maxLength={80} required />
          </FieldLabel>
        ) : null}
        <FieldLabel label={copy.parentFrameOptional}>
          <select className={inputClass} value={parentFrameId} onChange={(event) => setParentFrameId(event.target.value)}>
            <option value="">{copy.unplaced}</option>
            {sortBoardFrames(board.frames).map((frame) => <option key={frame.frame_id} value={frame.frame_id}>{frame.title}</option>)}
          </select>
        </FieldLabel>
        {error ? <p role="alert" className="board-state-danger">{error}</p> : null}
        <div className="board-dialog-actions">
          <button type="button" onClick={onClose} className="board-button-secondary">{copy.cancel}</button>
          <button type="submit" disabled={submitting || !title.trim()} className="board-button-primary">
            {submitting ? copy.saving : copy.addFrame}
          </button>
        </div>
      </form>
    </ModalShell>
  )
}

function RelationDialog({ board, selectedFrameId, relation, onClose, onCreate, onUpdate }: {
  board: BoardAggregate
  selectedFrameId: string | null
  relation?: BoardRelation | null
  onClose: () => void
  onCreate: (value: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onUpdate?: (relation: BoardRelation, patch: Record<string, unknown>) => Promise<BoardMutationOutcome>
}) {
  const copy = useBoardCopy()
  const frames = sortBoardFrames(board.frames)
  const defaultTarget = frames.find((frame) => frame.frame_id !== selectedFrameId)?.frame_id ?? ''
  const [sourceFrameId, setSourceFrameId] = useState(relation?.source_frame_id ?? selectedFrameId ?? frames[0]?.frame_id ?? '')
  const [targetFrameId, setTargetFrameId] = useState(relation?.target_frame_id ?? defaultTarget)
  const [relationType, setRelationType] = useState(relation?.relation_type ?? 'supports')
  const [customType, setCustomType] = useState(relation?.custom_type ?? '')
  const [label, setLabel] = useState(relation?.label ?? '')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!sourceFrameId || !targetFrameId || sourceFrameId === targetFrameId || (relationType === 'custom' && !customType.trim())) return
    setSubmitting(true)
    setError(null)
    const value = {
      source_frame_id: sourceFrameId,
      target_frame_id: targetFrameId,
      relation_type: relationType,
      custom_type: relationType === 'custom' ? customType.trim() : null,
      label: label.trim() || null,
      metadata: relation?.metadata ?? {},
    }
    const outcome = relation && onUpdate ? await onUpdate(relation, value) : await onCreate(value)
    setSubmitting(false)
    if (outcome === 'saved') onClose()
    else setError(outcome === 'conflict' ? copy.rebaseRequired : copy.saveError)
  }

  return (
    <ModalShell title={relation ? copy.editRelation : copy.addRelation} onClose={onClose}>
      <form className="board-dialog-form" onSubmit={submit}>
        <div className="board-field-grid">
          <FieldLabel label={copy.source}>
            <select className={inputClass} value={sourceFrameId} onChange={(event) => setSourceFrameId(event.target.value)}>
              {frames.map((frame) => <option key={frame.frame_id} value={frame.frame_id}>{frame.title}</option>)}
            </select>
          </FieldLabel>
          <FieldLabel label={copy.target}>
            <select className={inputClass} value={targetFrameId} onChange={(event) => setTargetFrameId(event.target.value)}>
              {frames.map((frame) => <option key={frame.frame_id} value={frame.frame_id}>{frame.title}</option>)}
            </select>
          </FieldLabel>
        </div>
        {sourceFrameId === targetFrameId ? <p role="alert" className="board-state-danger">{copy.relationEndpointsDistinct}</p> : null}
        <div className="board-field-grid">
          <FieldLabel label={copy.relationType}>
            <select className={inputClass} value={relationType} onChange={(event) => setRelationType(event.target.value)}>
              {BOARD_RELATION_TYPES.map((type) => <option key={type} value={type}>{humanize(type)}</option>)}
            </select>
          </FieldLabel>
          <FieldLabel label={copy.relationLabel}>
            <input className={inputClass} value={label} onChange={(event) => setLabel(event.target.value)} maxLength={255} />
          </FieldLabel>
        </div>
        {relationType === 'custom' ? (
          <FieldLabel label={copy.customType}>
            <input className={inputClass} value={customType} onChange={(event) => setCustomType(event.target.value)} maxLength={80} required />
          </FieldLabel>
        ) : null}
        {error ? <p role="alert" className="board-state-danger">{error}</p> : null}
        <div className="board-dialog-actions">
          <button type="button" onClick={onClose} className="board-button-secondary">{copy.cancel}</button>
          <button type="submit" disabled={submitting || !sourceFrameId || !targetFrameId || sourceFrameId === targetFrameId} className="board-button-primary">
            {submitting ? copy.saving : copy.save}
          </button>
        </div>
      </form>
    </ModalShell>
  )
}

function AttachmentDialog({ board, selectedFrameId, attachment, onClose, onCreate, onUpdate }: {
  board: BoardAggregate
  selectedFrameId: string | null
  attachment?: BoardAttachment | null
  onClose: () => void
  onCreate: (value: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onUpdate: (attachment: BoardAttachment, patch: Record<string, unknown>) => Promise<BoardMutationOutcome>
}) {
  const copy = useBoardCopy()
  const [frameId, setFrameId] = useState(attachment?.frame_id ?? selectedFrameId ?? '')
  const [kind, setKind] = useState(attachment?.attachment_kind ?? 'url')
  const [role, setRole] = useState(attachment?.role ?? 'reference')
  const [refId, setRefId] = useState(attachment?.ref_id ?? '')
  const [refVersion, setRefVersion] = useState(attachment?.ref_version ?? '')
  const [mediaType, setMediaType] = useState(attachment?.media_type ?? '')
  const [label, setLabel] = useState(attachment?.label ?? '')
  const [caption, setCaption] = useState(attachment?.caption ?? '')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!refId.trim()) return
    setSubmitting(true)
    setError(null)
    const value = {
      frame_id: frameId || null,
      attachment_kind: kind,
      role,
      ref_id: refId.trim(),
      ref_version: refVersion.trim() || null,
      media_type: mediaType.trim() || null,
      label: label.trim() || null,
      caption: caption.trim() || null,
      metadata: attachment?.metadata ?? {},
    }
    const outcome = attachment ? await onUpdate(attachment, value) : await onCreate(value)
    setSubmitting(false)
    if (outcome === 'saved') onClose()
    else setError(outcome === 'conflict' ? copy.rebaseRequired : copy.saveError)
  }

  return (
    <ModalShell title={attachment ? copy.editAttachment : copy.linkAttachment} onClose={onClose}>
      <p className="board-dialog-hint">{copy.attachmentReferenceDescription}</p>
      <form className="board-dialog-form" onSubmit={submit}>
        <FieldLabel label={copy.linkedFrame}>
          <select className={inputClass} value={frameId} onChange={(event) => setFrameId(event.target.value)}>
            <option value="">{copy.boardLevel}</option>
            {sortBoardFrames(board.frames).map((frame) => <option key={frame.frame_id} value={frame.frame_id}>{frame.title}</option>)}
          </select>
        </FieldLabel>
        <div className="board-field-grid">
          <FieldLabel label={copy.attachmentKind}>
            <select className={inputClass} value={kind} onChange={(event) => setKind(event.target.value)}>
              {BOARD_ATTACHMENT_KINDS.map((item) => <option key={item} value={item}>{humanize(item)}</option>)}
            </select>
          </FieldLabel>
          <FieldLabel label={copy.attachmentRole}>
            <select className={inputClass} value={role} onChange={(event) => setRole(event.target.value)}>
              {BOARD_ATTACHMENT_ROLES.map((item) => <option key={item} value={item}>{humanize(item)}</option>)}
            </select>
          </FieldLabel>
        </div>
        <FieldLabel label={copy.referenceId}>
          <input className={inputClass} value={refId} onChange={(event) => setRefId(event.target.value)} maxLength={512} required />
        </FieldLabel>
        <div className="board-field-grid">
          <FieldLabel label={copy.referenceVersion}>
            <input className={inputClass} value={refVersion} onChange={(event) => setRefVersion(event.target.value)} maxLength={80} />
          </FieldLabel>
          <FieldLabel label={copy.mediaType}>
            <input className={inputClass} value={mediaType} onChange={(event) => setMediaType(event.target.value)} maxLength={120} />
          </FieldLabel>
        </div>
        <FieldLabel label={copy.label}>
          <input className={inputClass} value={label} onChange={(event) => setLabel(event.target.value)} maxLength={255} />
        </FieldLabel>
        <FieldLabel label={copy.caption}>
          <textarea className={`${inputClass} board-field-textarea`} value={caption} onChange={(event) => setCaption(event.target.value)} />
        </FieldLabel>
        {error ? <p role="alert" className="board-state-danger">{error}</p> : null}
        <div className="board-dialog-actions">
          <button type="button" onClick={onClose} className="board-button-secondary">{copy.cancel}</button>
          <button type="submit" disabled={submitting || !refId.trim()} className="board-button-primary">
            {submitting ? copy.saving : copy.save}
          </button>
        </div>
      </form>
    </ModalShell>
  )
}

function FrameCard({ frame, rect, selected, relationCount, attachment, readonly, busy, canvasScale, onSelect, onSave, onDelete }: {
  frame: BoardFrame
  rect: FrameRect
  selected: boolean
  relationCount: number
  attachment: BoardAttachment | null
  readonly: boolean
  busy: boolean
  canvasScale: number
  onSelect: () => void
  onSave: (frame: BoardFrame, patch: Record<string, unknown>) => Promise<BoardMutationOutcome>
  onDelete: (frame: BoardFrame) => Promise<BoardMutationOutcome>
}) {
  const copy = useBoardCopy()
  const [title, setTitle] = useState(frame.title)
  const [summary, setSummary] = useState(frame.summary ?? '')
  const [frameType, setFrameType] = useState(frame.frame_type)
  const [customType, setCustomType] = useState(frame.custom_type ?? '')
  const [status, setStatus] = useState(frame.status)
  const [savePhase, setSavePhase] = useState<FrameSavePhase>('idle')
  const [position, setPosition] = useState({ x: rect.x, y: rect.y })
  const dragRef = useRef<{ pointerId: number; startX: number; startY: number; originX: number; originY: number } | null>(null)

  useEffect(() => {
    setTitle(frame.title)
    setSummary(frame.summary ?? '')
    setFrameType(frame.frame_type)
    setCustomType(frame.custom_type ?? '')
    setStatus(frame.status)
    setSavePhase('idle')
  }, [frame])

  useEffect(() => {
    if (!dragRef.current) setPosition({ x: rect.x, y: rect.y })
  }, [rect.x, rect.y])

  const dirty = title.trim() !== frame.title
    || (summary.trim() || null) !== frame.summary
    || frameType !== frame.frame_type
    || (frameType === 'custom' ? customType.trim() : null) !== frame.custom_type
    || status.trim() !== frame.status

  const saveContent = async () => {
    if (readonly || busy || !dirty || !title.trim() || (frameType === 'custom' && !customType.trim())) return
    setSavePhase('saving')
    const outcome = await onSave(frame, {
      title: title.trim(),
      summary: summary.trim() || null,
      frame_type: frameType,
      custom_type: frameType === 'custom' ? customType.trim() : null,
      status: status.trim() || 'active',
    })
    setSavePhase(outcome === 'saved' ? 'saved' : outcome === 'conflict' ? 'conflict' : 'error')
  }

  const beginDrag = (event: React.PointerEvent<HTMLElement>) => {
    if (readonly || busy || event.button !== 0 || (event.target as HTMLElement).closest('input, textarea, select, button, a')) return
    onSelect()
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originX: position.x,
      originY: position.y,
    }
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  const moveDrag = (event: React.PointerEvent<HTMLElement>) => {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    // The canvas transform scales the card, so screen pixels must be divided by
    // that scale before they become layout pixels.
    const scale = canvasScale > 0 ? canvasScale : 1
    setPosition({
      x: Math.max(24, Math.round(drag.originX + (event.clientX - drag.startX) / scale)),
      y: Math.max(104, Math.round(drag.originY + (event.clientY - drag.startY) / scale)),
    })
  }

  const finishDrag = (event: React.PointerEvent<HTMLElement>) => {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    dragRef.current = null
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
    if (position.x === rect.x && position.y === rect.y) return
    void onSave(frame, {
      layout: {
        ...frame.layout,
        x: position.x,
        y: position.y,
        width: rect.width,
        height: rect.height,
      },
    }).then((outcome) => {
      if (outcome !== 'saved') setPosition({ x: rect.x, y: rect.y })
    })
  }

  return (
    <article
      className="board-frame-card"
      data-frame-id={frame.frame_id}
      data-frame-editor-id={frame.frame_id}
      data-selected={selected}
      data-material={frameMaterial(frame)}
      style={{ left: position.x, top: position.y, width: rect.width, minHeight: rect.height }}
      onClick={onSelect}
      onPointerDown={beginDrag}
      onPointerMove={moveDrag}
      onPointerUp={finishDrag}
      onPointerCancel={finishDrag}
    >
      <span className="board-frame-stance" aria-hidden="true" />
      <div className="board-frame-kicker">
        <Grip size={12} />
        <select aria-label={`${frame.title} ${copy.type}`} disabled={readonly || busy} value={frameType} onChange={(event) => setFrameType(event.target.value)}>
          {BOARD_FRAME_TYPES.map((type) => <option key={type} value={type}>{humanize(type)}</option>)}
        </select>
        <span>·</span>
        <input aria-label={`${frame.title} ${copy.status}`} readOnly={readonly} disabled={busy} value={status} onChange={(event) => setStatus(event.target.value)} maxLength={30} />
        <span className="board-frame-revision">r{frame.entity_revision}</span>
      </div>
      {frameType === 'custom' ? (
        <input aria-label={`${frame.title} ${copy.customType}`} readOnly={readonly} disabled={busy} value={customType} onChange={(event) => setCustomType(event.target.value)} placeholder={copy.customType} className="board-frame-custom-type" maxLength={80} />
      ) : null}
      <input
        aria-label={`${copy.frameTitleAriaBase}: ${frame.title}`}
        className="board-frame-title"
        readOnly={readonly}
        disabled={busy}
        value={title}
        onChange={(event) => setTitle(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
            event.preventDefault()
            void saveContent()
          }
        }}
        maxLength={255}
      />
      <textarea
        aria-label={`${copy.frameSummaryAriaBase}: ${frame.title}`}
        className="board-frame-summary"
        readOnly={readonly}
        disabled={busy}
        value={summary}
        onChange={(event) => setSummary(event.target.value)}
        placeholder={copy.summary}
      />
      {attachment ? (
        <div className="board-evidence-shelf">
          <Paperclip size={13} />
          <span><strong>{attachment.label || attachment.ref_id}</strong><small>{humanize(attachment.attachment_kind)} · {humanize(attachment.role)}</small></span>
        </div>
      ) : null}
      <div className="board-frame-meta">
        <span>{relationCount} {copy.relations}</span>
        <span>{attachment ? `1 ${copy.attachments}` : ''}</span>
        <span className={`board-frame-save-state board-state-${savePhase}`} role="status">
          {savePhase === 'saving' ? copy.saving
            : savePhase === 'saved' ? copy.saved
              : savePhase === 'conflict' ? copy.rebaseRequired
                : savePhase === 'error' ? copy.saveError
                  : dirty ? copy.unsavedChanges : ''}
        </span>
        {!readonly && dirty ? (
          <button type="button" onClick={(event) => { event.stopPropagation(); void saveContent() }} disabled={busy || savePhase === 'saving'} className="board-frame-action">
            <Save size={12} /> {copy.save}
          </button>
        ) : null}
        {!readonly ? (
          <button type="button" onClick={(event) => {
            event.stopPropagation()
            if (window.confirm(copy.confirmDelete)) void onDelete(frame)
          }} disabled={busy} className="board-frame-action board-danger-action">
            <Trash2 size={12} /> {copy.delete}
          </button>
        ) : null}
      </div>
    </article>
  )
}

function RelationSentence({ board, relation, readonly, busy, onSelectFrame, onEdit, onDelete }: {
  board: BoardAggregate
  relation: BoardRelation
  readonly: boolean
  busy: boolean
  onSelectFrame: (frameId: string) => void
  onEdit: (relation: BoardRelation) => void
  onDelete: (relation: BoardRelation) => Promise<BoardMutationOutcome>
}) {
  const copy = useBoardCopy()
  const parts = relationSentenceParts(board, relation)
  return (
    <div className="board-relation-sentence" data-relation-id={relation.relation_id}>
      <Link2 size={13} />
      <button type="button" onClick={() => parts.source && onSelectFrame(parts.source.frame_id)}>{parts.source?.title || relation.source_frame_id}</button>
      <span>{parts.phrase}</span>
      <button type="button" onClick={() => parts.target && onSelectFrame(parts.target.frame_id)}>{parts.target?.title || relation.target_frame_id}</button>
      {parts.label ? <small>— {parts.label}</small> : null}
      {!readonly ? (
        <span className="board-relation-actions">
          <button type="button" onClick={() => onEdit(relation)} disabled={busy} aria-label={`Edit Relation ${relation.relation_id}`} className="board-icon-button"><Pencil size={12} /></button>
          <button type="button" onClick={() => void onDelete(relation)} disabled={busy} aria-label={`Delete Relation ${relation.relation_id}`} className="board-icon-button board-danger-action"><Trash2 size={12} /></button>
        </span>
      ) : null}
      <span className="sr-only">{copy.relations}</span>
    </div>
  )
}

export default function BoardEditorialCanvas(props: BoardEditorialCanvasProps) {
  const copy = useBoardCopy()
  const structureTriggerRef = useRef<HTMLButtonElement | null>(null)
  const contextTriggerRef = useRef<HTMLButtonElement | null>(null)
  const structureRailRef = useRef<HTMLElement | null>(null)
  const contextRailRef = useRef<HTMLElement | null>(null)
  const [structureFilter, setStructureFilter] = useState<StructureFilter>('all')
  const [structureOpen, setStructureOpen] = useState(false)
  const [contextOpen, setContextOpen] = useState(false)
  const [frameDialogOpen, setFrameDialogOpen] = useState(false)
  const [relationDialogOpen, setRelationDialogOpen] = useState(false)
  const [editingRelation, setEditingRelation] = useState<BoardRelation | null>(null)
  const [attachmentDialogOpen, setAttachmentDialogOpen] = useState(false)
  const [editingAttachment, setEditingAttachment] = useState<BoardAttachment | null>(null)
  const canvasScrollRef = useRef<HTMLDivElement | null>(null)
  const panRef = useRef<{ pointerId: number; startX: number; startY: number; originX: number; originY: number } | null>(null)
  const [panning, setPanning] = useState(false)
  const [autoFit, setAutoFit] = useState(true)
  const [view, setView] = useState({ scale: 1, x: 0, y: 0 })

  const sortedFrames = useMemo(() => sortBoardFrames(props.board.frames), [props.board.frames])
  const visibleFrames = useMemo(() => filterFrames(props.board, structureFilter), [props.board, structureFilter])
  const visibleFrameIds = useMemo(() => new Set(visibleFrames.map((frame) => frame.frame_id)), [visibleFrames])
  const selectedFrame = props.board.frames.find((frame) => frame.frame_id === props.selectedFrameId) ?? null
  const selectedRelations = selectedFrame
    ? props.board.relations.filter((relation) => relation.source_frame_id === selectedFrame.frame_id || relation.target_frame_id === selectedFrame.frame_id)
    : props.board.relations
  const selectedAttachments = props.board.attachments.filter((attachment) => attachment.frame_id === (selectedFrame?.frame_id ?? null))

  const frameRects = useMemo(() => {
    const entries = sortedFrames.map((frame, index) => [frame.frame_id, resolveFrameRect(frame, index)] as const)
    return new Map(entries)
  }, [sortedFrames])

  const canvasSize = useMemo(() => {
    let width = CANVAS_MIN_WIDTH
    let height = CANVAS_MIN_HEIGHT
    visibleFrames.forEach((frame) => {
      const rect = frameRects.get(frame.frame_id)
      if (!rect) return
      width = Math.max(width, rect.x + rect.width + 72)
      height = Math.max(height, rect.y + rect.height + 110)
    })
    return { width, height }
  }, [frameRects, visibleFrames])

  const visibleRelations = props.board.relations.filter((relation) => visibleFrameIds.has(relation.source_frame_id) && visibleFrameIds.has(relation.target_frame_id))

  const fitCanvas = useCallback((size: { width: number; height: number }) => {
    const element = canvasScrollRef.current
    if (!element) return
    const box = element.getBoundingClientRect()
    if (!box.width || !box.height) return
    const scale = Math.min(1, Math.max(MIN_FIT_SCALE, Math.min((box.width - 40) / size.width, (box.height - 40) / size.height)))
    setView({
      scale: Number(scale.toFixed(3)),
      x: Math.max(16, Math.round((box.width - size.width * scale) / 2)),
      y: Math.max(16, Math.round((box.height - size.height * scale) / 2)),
    })
  }, [])

  useEffect(() => {
    if (props.surfaceMode !== 'board' || !autoFit) return
    fitCanvas(canvasSize)
  }, [autoFit, canvasSize, fitCanvas, props.surfaceMode])

  useEffect(() => {
    const element = canvasScrollRef.current
    if (!element || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => { if (autoFit) fitCanvas(canvasSize) })
    observer.observe(element)
    return () => observer.disconnect()
  }, [autoFit, canvasSize, fitCanvas])

  const zoomBy = (factor: number) => {
    setAutoFit(false)
    setView((current) => ({ ...current, scale: Math.min(2, Math.max(0.2, Number((current.scale * factor).toFixed(3)))) }))
  }

  const beginPan = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || (event.target as HTMLElement).closest('.board-frame-card, .board-canvas-controls')) return
    panRef.current = { pointerId: event.pointerId, startX: event.clientX, startY: event.clientY, originX: view.x, originY: view.y }
    setPanning(true)
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  const movePan = (event: React.PointerEvent<HTMLDivElement>) => {
    const pan = panRef.current
    if (!pan || pan.pointerId !== event.pointerId) return
    setAutoFit(false)
    setView((current) => ({
      ...current,
      x: Math.round(pan.originX + event.clientX - pan.startX),
      y: Math.round(pan.originY + event.clientY - pan.startY),
    }))
  }

  const endPan = (event: React.PointerEvent<HTMLDivElement>) => {
    const pan = panRef.current
    if (!pan || pan.pointerId !== event.pointerId) return
    panRef.current = null
    setPanning(false)
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
  }

  useEffect(() => {
    if (!structureOpen && !contextOpen) return

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      if (contextOpen) {
        setContextOpen(false)
        contextTriggerRef.current?.focus()
        return
      }
      setStructureOpen(false)
      structureTriggerRef.current?.focus()
    }

    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [contextOpen, structureOpen])

  useEffect(() => {
    if (!structureOpen) return
    structureRailRef.current?.querySelector<HTMLElement>('.board-rail-overlay-close')?.focus()
  }, [structureOpen])

  useEffect(() => {
    if (!contextOpen) return
    contextRailRef.current?.querySelector<HTMLElement>('.board-rail-overlay-close')?.focus()
  }, [contextOpen])

  const filterItems: Array<{ id: StructureFilter; label: string; icon: React.ComponentType<{ size?: number }>; count: number }> = [
    { id: 'all', label: copy.all, icon: ListTree, count: props.board.frames.length },
    { id: 'current', label: copy.current, icon: ArrowUpRight, count: filterFrames(props.board, 'current').length },
    { id: 'tentative', label: copy.tentative, icon: AlertTriangle, count: filterFrames(props.board, 'tentative').length },
    { id: 'questions', label: copy.questions, icon: FileQuestion, count: filterFrames(props.board, 'questions').length },
    { id: 'evidence', label: copy.evidence, icon: Paperclip, count: filterFrames(props.board, 'evidence').length },
    { id: 'unplaced', label: copy.unplaced, icon: CircleHelp, count: filterFrames(props.board, 'unplaced').length },
  ]

  return (
    <div className="board-editorial-grid">
      <aside ref={structureRailRef} className="board-structure-rail" data-open={structureOpen} aria-label={copy.structure}>
        <div className="board-rail-identity">
          <div className="board-eyebrow">{copy.activeBoard}</div>
          <div className="board-rail-title">{props.board.title}</div>
          <p>{props.board.description || copy.noDescription}</p>
          <div className="board-checkpoint-pill"><span /> r{props.board.current_revision} · {copy.saved}</div>
          <button type="button" className="board-rail-overlay-close board-icon-button" aria-label={copy.closeRail} onClick={() => setStructureOpen(false)}><X size={15} /></button>
        </div>
        <div className="board-rail-scroll">
          <div className="board-section-label">{copy.structure}</div>
          <nav aria-label={copy.structureFilters}>
            {filterItems.map((item) => {
              const Icon = item.icon
              return (
                <button key={item.id} type="button" aria-current={structureFilter === item.id ? 'page' : undefined} onClick={() => setStructureFilter(item.id)} className="board-nav-item" data-active={structureFilter === item.id}>
                  <span className="board-nav-icon"><Icon size={13} /></span><span>{item.label}</span><span className="board-nav-count">{item.count}</span>
                </button>
              )
            })}
          </nav>
          <div className="board-section-label">{copy.frames}</div>
          <div className="board-frame-index">
            {visibleFrames.length === 0 ? <p>{copy.noFramesInView}</p> : visibleFrames.map((frame) => (
              <button key={frame.frame_id} type="button" data-frame-id={frame.frame_id} aria-pressed={props.selectedFrameId === frame.frame_id} onClick={() => {
                props.onSelectFrame(frame.frame_id)
                setStructureOpen(false)
              }} data-active={props.selectedFrameId === frame.frame_id}>
                <span>{frame.title}</span><small>{humanize(frame.custom_type || frame.frame_type)} · {frame.status}</small>
              </button>
            ))}
          </div>
          <div className="board-section-label">{copy.history}</div>
          <button type="button" onClick={props.onOpenHistory} className="board-nav-item"><span className="board-nav-icon"><History size={13} /></span><span>{copy.history}</span><span className="board-nav-count">r{props.board.current_revision}</span></button>
        </div>
        {!props.readonly ? <div className="board-rail-bottom"><button type="button" onClick={() => setFrameDialogOpen(true)} disabled={props.busy} className="board-new-frame"><Plus size={14} /> {copy.addFrame}</button></div> : null}
      </aside>

      <button type="button" className="board-rail-scrim" data-open={structureOpen || contextOpen} aria-label={copy.closeRail} onClick={() => { setStructureOpen(false); setContextOpen(false) }} />

      <main className="board-main-column">
        {props.header}
        <div className="board-authoring-surface">
          <button ref={structureTriggerRef} type="button" onClick={() => { setContextOpen(false); setStructureOpen(true) }} className="board-mobile-rail-trigger board-button-secondary" aria-expanded={structureOpen}><ListTree size={14} /> {copy.structure}</button>
        <button ref={contextTriggerRef} type="button" onClick={() => { setStructureOpen(false); setContextOpen(true) }} className="board-mobile-rail-trigger board-context-trigger board-button-secondary" aria-expanded={contextOpen}><ArrowUpRight size={14} /> {copy.context}</button>

        {props.surfaceMode === 'outline' ? (
          <section className="board-outline-surface" data-board-projection="outline">
            <div className="board-outline-heading"><h2>{props.board.title}</h2><p>{props.board.description || copy.noDescription}</p></div>
            <div className="board-outline-list">
              {visibleFrames.map((frame) => (
                <button key={frame.frame_id} type="button" data-frame-id={frame.frame_id} aria-pressed={props.selectedFrameId === frame.frame_id} data-selected={props.selectedFrameId === frame.frame_id} onClick={() => props.onSelectFrame(frame.frame_id)} className="board-outline-row">
                  <span>{frame.order_key || '—'}</span>
                  <span><strong>{frame.title}</strong><small>{frameDisplaySummary(frame) || copy.summary}</small></span>
                  <ArrowUpRight size={14} />
                </button>
              ))}
            </div>
          </section>
        ) : (
          <div
            ref={canvasScrollRef}
            className="board-canvas-scroll"
            data-board-projection="board"
            data-panning={panning}
            onPointerDown={beginPan}
            onPointerMove={movePan}
            onPointerUp={endPan}
            onPointerCancel={endPan}
          >
            <div className="board-spatial-canvas" style={{ width: canvasSize.width, height: canvasSize.height, transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}>
              <svg className="board-relation-layer" data-board-relations="true" viewBox={`0 0 ${canvasSize.width} ${canvasSize.height}`} aria-label={copy.relations}>
                {visibleRelations.map((relation) => {
                  const source = frameRects.get(relation.source_frame_id)
                  const target = frameRects.get(relation.target_frame_id)
                  if (!source || !target) return null
                  const path = relationPath(source, target)
                  const label = relation.label || humanize(relation.custom_type || relation.relation_type)
                  return (
                    <g key={relation.relation_id} data-relation-id={relation.relation_id}>
                      <path d={path.d} className="board-relation-line" />
                      <g className="board-relation-label" transform={`translate(${path.labelX} ${path.labelY})`}>
                        <rect x="-52" y="-11" width="104" height="22" rx="7" />
                        <text textAnchor="middle" dominantBaseline="central">{label}</text>
                      </g>
                    </g>
                  )
                })}
              </svg>
              {visibleFrames.length === 0 ? (
                <div className="board-canvas-empty">
                  <h3>{copy.emptyTitle}</h3>
                  <p>{copy.emptyDescription}</p>
                  {!props.readonly ? <button type="button" onClick={() => setFrameDialogOpen(true)} className="board-button-primary"><Plus size={15} /> {copy.addFrame}</button> : null}
                </div>
              ) : visibleFrames.map((frame) => {
                const rect = frameRects.get(frame.frame_id) ?? resolveFrameRect(frame, 0)
                const relationCount = props.board.relations.filter((relation) => relation.source_frame_id === frame.frame_id || relation.target_frame_id === frame.frame_id).length
                const attachment = props.board.attachments.find((item) => item.frame_id === frame.frame_id) ?? null
                return <FrameCard key={frame.frame_id} frame={frame} rect={rect} selected={props.selectedFrameId === frame.frame_id} relationCount={relationCount} attachment={attachment} readonly={props.readonly} busy={props.busy} canvasScale={view.scale} onSelect={() => props.onSelectFrame(frame.frame_id)} onSave={props.onSaveFrame} onDelete={props.onDeleteFrame} />
              })}
            </div>
            <div className="board-canvas-controls" data-html2canvas-ignore="true">
              <button type="button" onClick={() => zoomBy(1 / 1.2)} aria-label={copy.zoomOut}><Minus size={13} /></button>
              <output aria-live="off">{Math.round(view.scale * 100)}%</output>
              <button type="button" onClick={() => zoomBy(1.2)} aria-label={copy.zoomIn}><Plus size={13} /></button>
              <button type="button" onClick={() => { setAutoFit(true); fitCanvas(canvasSize) }} aria-label={copy.fitToView}><Maximize2 size={13} /></button>
            </div>
          </div>
        )}
        </div>
      </main>

      <aside ref={contextRailRef} className="board-context-rail" data-open={contextOpen} aria-label={copy.context}>
        <div className="board-inspector-head">
          <div><h2>{selectedFrame?.title || copy.context}</h2></div>
          <button type="button" className="board-rail-overlay-close board-icon-button" aria-label={copy.closeRail} onClick={() => setContextOpen(false)}><X size={15} /></button>
        </div>
        <div className="board-inspector-body">
          {selectedFrame ? (
            <>
              {selectedFrame.custom_type === CHAT_COMPARE_EVIDENCE ? <BoardCompareEvidence board={props.board} frame={selectedFrame} /> : null}
              <section className="board-property-group">
                <div className="board-property-title">{copy.exactIdentity}</div>
                <dl>
                  <div><dt>{copy.type}</dt><dd><span className="board-frame-badge" data-material={frameMaterial(selectedFrame)}><i />{humanize(selectedFrame.custom_type || selectedFrame.frame_type)}</span></dd></div>
                  <div><dt>{copy.status}</dt><dd>{selectedFrame.status}</dd></div>
                  <div><dt>{copy.frameId}</dt><dd className="board-mono">{selectedFrame.frame_id}</dd></div>
                  <div><dt>{copy.entityRevision}</dt><dd>r{selectedFrame.entity_revision}</dd></div>
                  <div><dt>{copy.updated}</dt><dd>{formatTimestamp(selectedFrame.updated_at)}</dd></div>
                </dl>
              </section>
              <section className="board-property-group">
                <div className="board-property-heading"><div className="board-property-title">{copy.relations}</div>{!props.readonly ? <button type="button" onClick={() => setRelationDialogOpen(true)} disabled={props.busy || props.board.frames.length < 2} className="board-icon-button" aria-label={copy.addRelation}><Plus size={14} /></button> : null}</div>
                <div className="board-inspector-list">
                  {selectedRelations.length === 0 ? <p>{copy.noRelations}</p> : selectedRelations.map((relation) => (
                    <RelationSentence key={relation.relation_id} board={props.board} relation={relation} readonly={props.readonly} busy={props.busy} onSelectFrame={props.onSelectFrame} onEdit={setEditingRelation} onDelete={props.onDeleteRelation} />
                  ))}
                </div>
              </section>
              <section className="board-property-group">
                <div className="board-property-heading"><div className="board-property-title">{copy.linkedEvidence}</div>{!props.readonly ? <button type="button" onClick={() => setAttachmentDialogOpen(true)} disabled={props.busy} className="board-icon-button" aria-label={copy.linkAttachment}><Plus size={14} /></button> : null}</div>
                <div className="board-inspector-list">
                  {selectedAttachments.length === 0 ? <p>{copy.noAttachments}</p> : selectedAttachments.map((attachment) => (
                    <article key={attachment.attachment_id} className="board-attachment-card">
                      <div><Paperclip size={14} /><span><strong>{attachment.label || attachment.ref_id}</strong><small>{humanize(attachment.attachment_kind)} · {humanize(attachment.role)}</small></span></div>
                      <p>{attachment.caption || attachment.ref_id}</p>
                      {!props.readonly ? <div className="board-attachment-actions"><button type="button" onClick={() => setEditingAttachment(attachment)} disabled={props.busy}><Pencil size={11} /> {copy.edit}</button><button type="button" onClick={() => void props.onUnlinkAttachment(attachment)} disabled={props.busy} className="board-danger-action"><Unlink size={11} /> {copy.unlink}</button></div> : null}
                    </article>
                  ))}
                </div>
              </section>
            </>
          ) : <p className="board-inspector-empty">{copy.noFrameSelected}</p>}
          <section className="board-property-group">
            <div className="board-property-title">{copy.boardTruth}</div>
            <dl>
              <div><dt>{copy.boardId}</dt><dd className="board-mono">{props.board.board_id}</dd></div>
              <div><dt>{copy.boardRevision}</dt><dd>r{props.board.current_revision}</dd></div>
              <div><dt>{copy.scope}</dt><dd>{props.board.scope}</dd></div>
              <div><dt>{copy.frames}</dt><dd>{props.board.frames.length}</dd></div>
              <div><dt>{copy.relations}</dt><dd>{props.board.relations.length}</dd></div>
              <div><dt>{copy.attachments}</dt><dd>{props.board.attachments.length}</dd></div>
            </dl>
            {props.board.truncated ? <div className="board-status-panel board-state-warning">{copy.truncated}</div> : null}
          </section>
          {!props.readonly ? <button type="button" onClick={() => setRelationDialogOpen(true)} disabled={props.busy || props.board.frames.length < 2} className="board-button-secondary board-inspector-action"><Link2 size={13} /> {copy.addRelation}</button> : null}
        </div>
      </aside>

      {frameDialogOpen ? <AddFrameDialog board={props.board} onClose={() => setFrameDialogOpen(false)} onSubmit={props.onAddFrame} /> : null}
      {relationDialogOpen ? <RelationDialog board={props.board} selectedFrameId={props.selectedFrameId} onClose={() => setRelationDialogOpen(false)} onCreate={props.onAddRelation} /> : null}
      {editingRelation ? <RelationDialog board={props.board} selectedFrameId={props.selectedFrameId} relation={editingRelation} onClose={() => setEditingRelation(null)} onCreate={props.onAddRelation} onUpdate={props.onUpdateRelation} /> : null}
      {attachmentDialogOpen ? <AttachmentDialog board={props.board} selectedFrameId={props.selectedFrameId} onClose={() => setAttachmentDialogOpen(false)} onCreate={props.onLinkAttachment} onUpdate={props.onUpdateAttachment} /> : null}
      {editingAttachment ? <AttachmentDialog board={props.board} selectedFrameId={props.selectedFrameId} attachment={editingAttachment} onClose={() => setEditingAttachment(null)} onCreate={props.onLinkAttachment} onUpdate={props.onUpdateAttachment} /> : null}
    </div>
  )
}
