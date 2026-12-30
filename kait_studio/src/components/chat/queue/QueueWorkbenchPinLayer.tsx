import clsx from 'clsx'
import { ChevronDown, ChevronLeft, ClipboardList, ListTodo, Lock, LockOpen, RefreshCw, SendHorizontal } from 'lucide-react'
import { memo, useMemo, useState, type FocusEvent } from 'react'
import { createPortal } from 'react-dom'

import type { QueueWorkbenchItem, QueueWorkbenchVariant } from './queueWorkbenchTypes'
import type { SessionActivitySnapshot } from '../sessionActivity'
import { useQueueWorkbench } from './useQueueWorkbench'

const statusTone: Record<string, string> = {
  queued: 'bg-ide-muted/60 text-ide-muted border-ide-border/70',
  launching: 'bg-amber-400/10 text-amber-300 border-amber-400/30',
  running: 'bg-sky-400/10 text-sky-300 border-sky-400/30',
  completed: 'bg-emerald-400/10 text-emerald-300 border-emerald-400/30',
  failed: 'bg-rose-500/10 text-rose-300 border-rose-500/30',
  cancelled: 'bg-ide-muted/20 text-ide-muted border-ide-border/60',
}

function formatTime(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

function QueueItemRow({ item }: { item: QueueWorkbenchItem }) {
  const [expanded, setExpanded] = useState(false)
  const tone = statusTone[item.status] || statusTone.queued
  const time = formatTime(item.completedAt || item.launchedAt || item.updatedAt || item.createdAt)
  return (
    <button
      type="button"
      onClick={() => setExpanded((value) => !value)}
      className="w-full rounded-xl border border-ide-border/60 bg-[var(--color-base)] px-2.5 py-2 text-left transition-colors hover:border-ide-accent/35 hover:bg-[var(--color-mantle)] focus:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/35"
      aria-expanded={expanded}
    >
      <div className="mb-1.5 flex items-center gap-1.5">
        <span className={clsx('inline-flex shrink-0 items-center rounded-full border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em]', tone)}>
          {item.status.replace(/_/g, ' ')}
        </span>
        <span className="min-w-0 flex-1 truncate text-[10px] text-ide-muted">
          {item.position ? `#${item.position}` : 'queue'} · {time}
        </span>
      </div>
      <div className={clsx('text-xs leading-5 text-ide-text', expanded ? 'whitespace-pre-wrap' : 'line-clamp-2')}>
        {item.instruction || '(empty queue instruction)'}
      </div>
      {expanded ? (
        <div className="mt-2 space-y-1 border-t border-ide-border/50 pt-2 text-[10px] text-ide-muted">
          {item.launchedTicketId ? <div className="truncate">launched: {item.launchedTicketId}</div> : null}
          {item.afterTicketId ? <div className="truncate">after: {item.afterTicketId}</div> : null}
          <div className="truncate">queue item: {item.queueItemId}</div>
        </div>
      ) : null}
    </button>
  )
}

export interface QueueWorkbenchPinLayerProps {
  variant: QueueWorkbenchVariant
  sessionId?: string | null
  sessionKey: string
  sessionName?: string | null
  currentAIId?: string | null
  currentAIName?: string | null
  activity: SessionActivitySnapshot
  className?: string
}

function QueueWorkbenchPinLayer({
  variant,
  sessionId = null,
  sessionKey,
  sessionName = null,
  currentAIId = null,
  currentAIName = null,
  activity,
  className,
}: QueueWorkbenchPinLayerProps) {
  const [pinned, setPinned] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [hovered, setHovered] = useState(false)
  const [focusWithin, setFocusWithin] = useState(false)
  const [draft, setDraft] = useState('')
  const compact = variant === 'mini'
  const visible = pinned || expanded || hovered || focusWithin
  const panelOpen = pinned || expanded
  const affordanceOpen = visible || panelOpen
  const queue = useQueueWorkbench({
    sessionId,
    sessionKey,
    sessionName,
    currentAIId,
    currentAIName,
    enabled: visible,
    activity,
  })
  const activeCount = useMemo(() => queue.items.filter((item) => item.status === 'queued' || item.status === 'launching' || item.status === 'running').length, [queue.items])
  const selectedWorkerLabel = queue.selectedWorker?.workerAiName || 'Select worker ticket'

  const handleFocus = () => setFocusWithin(true)
  const handleBlur = (event: FocusEvent<HTMLDivElement>) => {
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocusWithin(false)
  }
  const handleSubmit = async () => {
    const submitted = await queue.submitQueueInstruction(draft)
    if (submitted) setDraft('')
  }

  const layer = (
    <div
      className={clsx(
        'queue-workbench-pin-layer pointer-events-none fixed z-portal',
        compact ? 'right-1 top-14' : 'right-0 top-16',
        className,
      )}
      data-queue-workbench-variant={variant}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocus={handleFocus}
      onBlur={handleBlur}
    >
      <div className="pointer-events-auto relative flex items-start justify-end">
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          className={clsx(
            'relative inline-flex h-10 items-center justify-center border border-ide-border/70 bg-[var(--color-base)] text-xs font-medium text-ide-muted transition-colors duration-150 hover:border-ide-accent/35 hover:bg-[var(--color-mantle)] hover:text-ide-text focus:outline-none focus-visible:ring-2',
            affordanceOpen ? 'min-w-10 gap-1 rounded-full px-2' : 'w-4 rounded-l-full rounded-r-none px-0',
            visible && 'text-ide-text',
          )}
          aria-expanded={panelOpen}
          aria-label="Queue workbench"
          title="Queue workbench"
        >
          {affordanceOpen ? <ListTodo size={compact ? 13 : 14} /> : <ChevronLeft size={12} />}
          {activeCount > 0 ? (
            <span className={clsx('inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-ide-accent px-1 text-[10px] font-semibold text-white', affordanceOpen ? 'ml-0.5' : 'absolute -left-1 -top-1')}>
              {activeCount}
            </span>
          ) : null}
          {affordanceOpen ? <ChevronDown size={12} className={clsx('transition-transform', panelOpen && 'rotate-180')} /> : null}
        </button>

        {panelOpen ? (
          <aside
            className={clsx(
              'absolute right-0 top-12 w-[min(340px,calc(100vw-2rem))] rounded-2xl border border-ide-border/80 bg-[var(--color-base)] p-3 text-ide-text',
              compact && 'w-[min(310px,calc(100vw-1rem))]'
            )}
            aria-label="Queue workbench details"
          >
            <div className="mb-3 flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-ide-text"><ClipboardList size={13} /> Queue Workbench</div>
                <div className="truncate text-[11px] text-ide-muted">{queue.sessionName || queue.sessionKey}</div>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <button type="button" onClick={() => void queue.refresh()} className="btn-icon-sm" title="Refresh queue" aria-label="Refresh queue" disabled={queue.refreshing}>
                  <RefreshCw size={13} className={clsx(queue.refreshing && 'animate-spin')} />
                </button>
                <button type="button" onClick={() => setPinned((value) => !value)} className={pinned ? 'btn-icon-sm-active' : 'btn-icon-sm'} aria-pressed={pinned} title={pinned ? 'Unlock queue workbench' : 'Pin queue workbench open'}>
                  {pinned ? <Lock size={13} /> : <LockOpen size={13} />}
                </button>
              </div>
            </div>

            <div className="space-y-3">
              <section>
                <label className="mb-1.5 block text-[10px] font-semibold uppercase tracking-[0.1em] text-ide-muted" htmlFor={`queue-worker-${sessionKey}`}>
                  Target worker
                </label>
                <select
                  id={`queue-worker-${sessionKey}`}
                  value={queue.selectedTicketId || ''}
                  onChange={(event) => queue.selectTicket(event.target.value || null)}
                  className="w-full rounded-xl border border-ide-border/70 bg-[var(--color-mantle)] px-2.5 py-2 text-xs text-ide-text outline-none focus:ring-2"
                  disabled={queue.workers.length === 0}
                  title={selectedWorkerLabel}
                >
                  {queue.workers.length === 0 ? <option value="">No worker tickets</option> : null}
                  {queue.workers.filter((worker) => Boolean(worker.ticketId)).map((worker) => (
                    <option key={worker.ticketId || worker.id} value={worker.ticketId || ''}>
                      {worker.workerAiName} · {worker.status}
                    </option>
                  ))}
                </select>
              </section>

              <section>
                <label className="mb-1.5 block text-[10px] font-semibold uppercase tracking-[0.1em] text-ide-muted" htmlFor={`queue-draft-${sessionKey}`}>
                  New queued task
                </label>
                <textarea
                  id={`queue-draft-${sessionKey}`}
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  placeholder="Add a prompt to this worker session queue…"
                  rows={3}
                  className="min-h-[76px] w-full resize-none rounded-xl border border-ide-border/70 bg-[var(--color-mantle)] px-2.5 py-2 text-xs leading-5 text-ide-text outline-none focus:ring-2"
                  disabled={!queue.canSubmit || queue.submitting}
                />
                <div className="mt-2 flex items-center justify-between gap-2">
                  <span className="min-w-0 truncate text-[10px] text-ide-muted">
                    {queue.selectedTicketId ? `ticket ${queue.selectedTicketId.slice(0, 8)}…` : 'Open Session activity after delegating to create a worker ticket.'}
                  </span>
                  <button
                    type="button"
                    onClick={() => void handleSubmit()}
                    disabled={!queue.canSubmit || queue.submitting || draft.trim().length === 0}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-ide-accent px-2.5 py-1.5 text-[11px] font-semibold text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    <SendHorizontal size={12} /> Add
                  </button>
                </div>
              </section>

              {queue.error ? (
                <div className="rounded-xl border border-rose-500/25 bg-rose-500/10 px-3 py-2 text-[11px] text-rose-200">
                  {queue.error}
                </div>
              ) : null}

              <section>
                <div className="mb-1.5 flex items-center justify-between gap-2 text-[10px] font-semibold uppercase tracking-[0.1em] text-ide-muted">
                  <span>Timeline</span>
                  {queue.lastUpdatedAt ? <span>{formatTime(new Date(queue.lastUpdatedAt).toISOString())}</span> : null}
                </div>
                {queue.loading ? (
                  <div className="rounded-xl border border-dashed border-ide-border/70 px-3 py-3 text-[11px] text-ide-muted">Loading queue…</div>
                ) : queue.items.length > 0 ? (
                  <div className="max-h-[320px] space-y-1.5 overflow-y-auto pr-1">
                    {queue.items.map((item) => <QueueItemRow key={item.queueItemId} item={item} />)}
                  </div>
                ) : (
                  <div className="rounded-xl border border-dashed border-ide-border/70 px-3 py-3 text-[11px] text-ide-muted">
                    No queued prompts for the selected worker session.
                  </div>
                )}
              </section>
            </div>
          </aside>
        ) : null}
      </div>
    </div>
  )

  if (typeof document === 'undefined' || !document.body) return null
  return createPortal(layer, document.body)
}

export default memo(QueueWorkbenchPinLayer)
