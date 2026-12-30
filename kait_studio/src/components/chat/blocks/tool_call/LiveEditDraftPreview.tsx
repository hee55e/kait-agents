/**
 * Edit / batch_edit live preview: the +/- shape of the patch as it streams.
 *
 * The model hands an edit over as two operands — "replace THIS with THAT" — so
 * rendering them as `-` and `+` shows the operation's own shape. Nothing is
 * matched against file content and no unified diff is generated here.
 *
 * This is NOT Diff Review. Diff Review is the applied, canonical-result-owned
 * surface (DiffStyle); it is reached only from a `file_diff` result and never
 * from arguments (routing.test.ts, liveEditDiffStreaming.test.ts). The two are
 * kept visually distinct on purpose: an edit can still fail to match or be a
 * dry_run, so this preview must read as "what was asked for", not "what landed".
 */
import { useEffect, useRef } from 'react'
import clsx from 'clsx'

import type { LiveEditDraft, LiveEditEntry, LiveEditOp } from '../../utils/liveEditDraft'

const OP_LABEL: Record<LiveEditOp, string> = {
  replace: 'replace',
  remove: 'remove',
  insert_before: 'insert ↑',
  insert_after: 'insert ↓',
  append: 'append',
}

function fileName(path: string | null): string | null {
  if (!path) return null
  const segments = path.split(/[\\/]/).filter(Boolean)
  return segments[segments.length - 1] || path
}

/** One side of an edit, gutter-marked. Plain lines — no line numbers, no hunks. */
function MarkedLines({ text, marker }: { text: string; marker: '+' | '-' }) {
  const isAdd = marker === '+'
  return (
    <div
      className={clsx(
        'min-w-0 font-mono text-[10.5px] leading-[1.5]',
        isAdd ? 'text-[var(--status-success-text)]' : 'text-[var(--status-danger-text)]'
      )}
      data-live-edit-side={isAdd ? 'added' : 'removed'}
    >
      {text.split('\n').map((line, index) => (
        <div key={index} className="flex min-w-0 gap-1.5">
          <span aria-hidden="true" className="shrink-0 select-none opacity-60">
            {marker}
          </span>
          <span className="min-w-0 whitespace-pre-wrap break-words">{line}</span>
        </div>
      ))}
    </div>
  )
}

function EditRow({ entry }: { entry: LiveEditEntry }) {
  return (
    <div className="min-w-0 border-t px-2 py-1 first:border-t-0" data-live-edit-row>
      <div className="flex min-w-0 items-center gap-1.5">
        <span className="shrink-0 rounded-sm px-1 font-mono text-[9px] leading-[1.4] text-ide-muted">
          {OP_LABEL[entry.op]}
        </span>
        {entry.line !== undefined && (
          <span className="shrink-0 font-mono text-[9px]">L{entry.line}</span>
        )}
        {entry.replaceAll && (
          <span className="shrink-0 font-mono text-[9px]">all</span>
        )}
        {entry.anchor !== undefined && (
          <span
            className="min-w-0 truncate font-mono text-[9px]"
            title={entry.anchor}
          >
            @ {entry.anchor}
          </span>
        )}
      </div>
      <div className="mt-0.5 space-y-0.5">
        {entry.removed !== undefined && <MarkedLines text={entry.removed} marker="-" />}
        {entry.added !== undefined && <MarkedLines text={entry.added} marker="+" />}
      </div>
    </div>
  )
}

export function LiveEditDraftPreview({ draft }: { draft: LiveEditDraft }) {
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const isBatch = draft.action === 'batch_edit'
  const { added, removed } = draft.stats
  // Follow the newest edit as it streams in, same as the write draft.
  const growthSignal = added + removed + draft.editCount

  useEffect(() => {
    const node = scrollRef.current
    if (node) node.scrollTop = node.scrollHeight
  }, [growthSignal])

  return (
    <div
      className="mt-1.5 min-w-0 overflow-hidden rounded-md border border-ide-border/50"
      data-testid="live-edit-draft"
    >
      <div className="flex min-w-0 items-center gap-2 border-b border-ide-border/40 px-2 py-1">
        <span className="min-w-0 truncate font-mono text-[10.5px] text-ide-muted">
          {isBatch
            ? `${draft.files.length} ${draft.files.length === 1 ? 'file' : 'files'}`
            : fileName(draft.files[0]?.path ?? null) || 'edit'}
        </span>
        <span
          className="ml-auto inline-flex shrink-0 items-center gap-1 font-mono text-[9px] leading-none font-semibold tabular-nums"
          data-testid="live-edit-stats"
        >
          {added > 0 && <span className="text-[var(--status-success-text)]">+{added}</span>}
          {removed > 0 && <span className="text-[var(--status-danger-text)]">−{removed}</span>}
          {added === 0 && removed === 0 && (
            <span className="">
              {draft.editCount} {draft.editCount === 1 ? 'edit' : 'edits'}
            </span>
          )}
        </span>
      </div>

      <div ref={scrollRef} className="max-h-48 overflow-auto">
        {draft.files.map((file, fileIndex) => (
          <div key={`${file.path ?? 'file'}:${fileIndex}`} className="min-w-0">
            {isBatch && (
              <div
                className="min-w-0 truncate border-t bg-ide-hover/[0.06] px-2 py-0.5 font-mono text-[10px] text-ide-muted first:border-t-0"
                title={file.path ?? undefined}
              >
                {fileName(file.path) || 'file'}
              </div>
            )}
            {file.edits.map((entry, editIndex) => (
              <EditRow key={`${fileIndex}:${editIndex}`} entry={entry} />
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}

export default LiveEditDraftPreview
