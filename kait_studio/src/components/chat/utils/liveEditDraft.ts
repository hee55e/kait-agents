/**
 * Edit / batch_edit face of the live tool-argument projection.
 *
 * `write` streams one text body, so it renders as one growing draft. `edit`
 * streams an `edits` array and `batch_edit` streams a `files` array of those,
 * so the equivalent detail is per-edit: which operation, what text it targets,
 * and the replacement growing character by character.
 *
 * This echoes the streamed arguments and nothing else. It is NOT a diff: no
 * unified diff is computed, no diff rows are produced, and no file content is
 * read. Diff Review stays canonical-result-owned (liveEditDiffStreaming.test.ts).
 */

import { parsePartialArguments } from './liveToolArguments'

export type LiveEditOp = 'replace' | 'remove' | 'insert_before' | 'insert_after' | 'append'

export interface LiveEditEntry {
  op: LiveEditOp
  /**
   * Text this edit takes out — `oldText` on replace/remove. Renders as `-`.
   * An insert's `anchor` is deliberately NOT here: an anchor is a location,
   * not a removal, and counting it as removed would overstate the change.
   */
  removed?: string
  /** Text this edit puts in — `newText` on replace, `content` on insert/append. Renders as `+`. */
  added?: string
  /** Location an insert is positioned against. Context only, never counted. */
  anchor?: string
  line?: number
  replaceAll?: boolean
}

/** Running +/- line counts across every streamed edit. */
export interface LiveEditStats {
  added: number
  removed: number
}

export interface LiveEditFileDraft {
  path: string | null
  edits: LiveEditEntry[]
}

export interface LiveEditDraft {
  action: string
  files: LiveEditFileDraft[]
  editCount: number
  stats: LiveEditStats
}

const EDIT_ACTIONS = new Set(['edit', 'batch_edit'])
const VALID_OPS = new Set<LiveEditOp>([
  'replace',
  'remove',
  'insert_before',
  'insert_after',
  'append',
])

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function asText(value: unknown): string | undefined {
  return typeof value === 'string' && value ? value : undefined
}

function normalizeOp(value: unknown): LiveEditOp {
  const raw = typeof value === 'string' ? value.trim().toLowerCase() : ''
  return VALID_OPS.has(raw as LiveEditOp) ? (raw as LiveEditOp) : 'replace'
}

function toEditEntry(value: unknown): LiveEditEntry | null {
  const record = asRecord(value)
  if (!record) return null

  const op = normalizeOp(record.op)
  const entry: LiveEditEntry = { op }

  const removed = asText(record.oldText)
  if (removed !== undefined) entry.removed = removed

  // `newText` is the replacement; `content` is what insert/append writes in.
  const added = asText(record.newText) ?? asText(record.content)
  if (added !== undefined) entry.added = added

  const anchor = asText(record.anchor)
  if (anchor !== undefined) entry.anchor = anchor

  if (typeof record.line === 'number' && Number.isFinite(record.line)) entry.line = record.line
  if (record.replace_all === true) entry.replaceAll = true

  return entry
}

function countLines(text: string | undefined): number {
  if (!text) return 0
  return text.split('\n').length
}

function toEditList(value: unknown): LiveEditEntry[] {
  if (!Array.isArray(value)) return []
  return value.map(toEditEntry).filter((entry): entry is LiveEditEntry => entry !== null)
}

export function extractLiveEditDraft(
  partialArguments: unknown,
  fallbackArguments?: unknown
): LiveEditDraft | null {
  const args = parsePartialArguments(partialArguments, fallbackArguments)
  if (!args) return null

  const action = typeof args.action === 'string' ? args.action.trim().toLowerCase() : ''
  if (!EDIT_ACTIONS.has(action)) return null

  const files: LiveEditFileDraft[] = []

  if (Array.isArray(args.files)) {
    for (const rawFile of args.files) {
      const file = asRecord(rawFile)
      if (!file) continue
      files.push({
        path: asText(file.path) ?? null,
        edits: toEditList(file.edits),
      })
    }
  }

  const singleFileEdits = toEditList(args.edits)
  const singleFilePath = asText(args.path) ?? null
  if (singleFileEdits.length > 0 || (files.length === 0 && singleFilePath)) {
    files.push({ path: singleFilePath, edits: singleFileEdits })
  }

  if (files.length === 0) return null

  // Counts come straight from the operands the model supplied. Nothing is
  // matched against file content and no unified diff is produced — this is the
  // edit's own +/- shape, not Diff Review (which stays canonical-result-owned).
  const stats = files.reduce<LiveEditStats>(
    (totals, file) => {
      for (const edit of file.edits) {
        totals.added += countLines(edit.added)
        totals.removed += countLines(edit.removed)
      }
      return totals
    },
    { added: 0, removed: 0 }
  )

  return {
    action,
    files,
    editCount: files.reduce((total, file) => total + file.edits.length, 0),
    stats,
  }
}
