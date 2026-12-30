import { ArrowRight, Link2 } from 'lucide-react'

import { BOARD_COPY } from './boardCopy'
import type {
  BoardAggregate,
  BoardFrame,
  BoardProjection,
  BoardRelation,
  BoardSurfaceMode,
} from './boardTypes'

interface ProjectionProps {
  board: BoardAggregate
  selectedFrameId: string | null
  onSelectFrame: (frameId: string) => void
}

const RELATION_PHRASES: Record<string, string> = {
  supports: 'supports',
  informs: 'informs',
  constrains: 'constrains',
  depends_on: 'depends on',
  precedes: 'precedes',
  references: 'references',
  contradicts: 'contradicts',
  produces: 'produces',
  verifies: 'verifies',
  contains: 'contains',
  variant_of: 'is a variant of',
  custom: 'relates to',
}

export function resolveBoardSurfaceMode(surfaceMode: unknown, legacyProjection?: unknown): BoardSurfaceMode {
  if (surfaceMode === 'board' || surfaceMode === 'outline') return surfaceMode
  return legacyProjection === 'storyboard' ? 'outline' : 'board'
}

export function legacyProjectionForSurfaceMode(mode: BoardSurfaceMode): BoardProjection {
  return mode === 'outline' ? 'storyboard' : 'overview'
}

export function relationPhrase(relation: BoardRelation): string {
  if (relation.relation_type === 'custom' && relation.custom_type?.trim()) {
    return relation.custom_type.trim().replaceAll('_', ' ')
  }
  return RELATION_PHRASES[relation.relation_type] ?? relation.relation_type.replaceAll('_', ' ') ?? BOARD_COPY.relationSentenceFallback
}

export function frameDisplaySummary(frame: BoardFrame): string {
  if (frame.summary?.trim()) return frame.summary.trim()
  for (const key of ['text', 'body']) {
    const value = frame.content[key]
    if (typeof value === 'string' && value.trim()) return value.trim()
  }
  return ''
}

export function sortBoardFrames(frames: BoardFrame[]): BoardFrame[] {
  return [...frames].sort((left, right) => {
    const order = (left.order_key ?? '').localeCompare(right.order_key ?? '')
    return order || left.created_at.localeCompare(right.created_at) || left.title.localeCompare(right.title)
  })
}

export function relationSentenceParts(board: BoardAggregate, relation: BoardRelation) {
  const frameById = new Map(board.frames.map((frame) => [frame.frame_id, frame]))
  return {
    source: frameById.get(relation.source_frame_id) ?? null,
    target: frameById.get(relation.target_frame_id) ?? null,
    phrase: relationPhrase(relation),
    label: relation.label?.trim() || null,
  }
}

function LegacyFrameRow({ frame, selected, onSelect, outline }: {
  frame: BoardFrame
  selected: boolean
  onSelect: () => void
  outline: boolean
}) {
  return (
    <button
      type="button"
      data-frame-id={frame.frame_id}
      aria-pressed={selected}
      onClick={onSelect}
      className={outline
        ? 'board-outline-row w-full text-left focus:outline-none focus:ring-2 focus:ring-ide-accent'
        : 'board-frame-section block w-full text-left focus:outline-none focus:ring-2 focus:ring-ide-accent'}
      data-selected={selected}
    >
      {outline ? <span className="text-[11px] text-ide-muted">{frame.order_key || '—'}</span> : null}
      <span className="min-w-0">
        <span className="block text-[11px] font-medium uppercase tracking-[0.12em] text-ide-muted">
          {frame.custom_type || frame.frame_type.replaceAll('_', ' ')} · {frame.status}
        </span>
        <span className="mt-1 block text-base font-semibold text-ide-text">{frame.title}</span>
        {frameDisplaySummary(frame) ? (
          <span className="mt-2 block text-sm leading-6 text-ide-muted">{frameDisplaySummary(frame)}</span>
        ) : null}
      </span>
      {outline ? <ArrowRight size={14} className="mt-1 text-ide-muted" /> : null}
    </button>
  )
}

function LegacyBoardProjection(props: ProjectionProps & { outline: boolean }) {
  const frames = sortBoardFrames(props.board.frames)
  if (frames.length === 0) {
    return (
      <div className="py-16 text-center" data-board-projection={props.outline ? 'outline' : 'board'}>
        <div className="text-base font-semibold text-ide-text">{BOARD_COPY.emptyTitle}</div>
        <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-ide-muted">{BOARD_COPY.emptyDescription}</p>
      </div>
    )
  }

  return (
    <div data-board-projection={props.outline ? 'outline' : 'board'}>
      {frames.map((frame) => (
        <LegacyFrameRow
          key={frame.frame_id}
          frame={frame}
          outline={props.outline}
          selected={props.selectedFrameId === frame.frame_id}
          onSelect={() => props.onSelectFrame(frame.frame_id)}
        />
      ))}
      {!props.outline ? (
        <section className="mt-8 border-t border-ide-border/60 pt-6">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.12em] text-ide-muted">
            <Link2 size={14} /> {BOARD_COPY.relations}
          </div>
          <div className="mt-3">
            {props.board.relations.map((relation) => {
              const parts = relationSentenceParts(props.board, relation)
              return (
                <div key={relation.relation_id} className="board-relation-sentence" data-relation-id={relation.relation_id}>
                  <button type="button" onClick={() => parts.source && props.onSelectFrame(parts.source.frame_id)} className="font-medium text-ide-text">
                    {parts.source?.title || relation.source_frame_id}
                  </button>
                  <span className="text-ide-muted">{parts.phrase}</span>
                  <button type="button" onClick={() => parts.target && props.onSelectFrame(parts.target.frame_id)} className="font-medium text-ide-text">
                    {parts.target?.title || relation.target_frame_id}
                  </button>
                  {parts.label ? <span className="text-xs text-ide-muted">— {parts.label}</span> : null}
                </div>
              )
            })}
          </div>
        </section>
      ) : null}
    </div>
  )
}

export function BoardProjectionView({ projection, ...props }: ProjectionProps & { projection: BoardProjection }) {
  return <LegacyBoardProjection {...props} outline={resolveBoardSurfaceMode(undefined, projection) === 'outline'} />
}
