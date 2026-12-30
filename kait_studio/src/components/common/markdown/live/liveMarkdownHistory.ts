import type { MarkdownHistorySnapshot, MarkdownHistoryState } from './liveMarkdownTypes'

export const MARKDOWN_LIVE_HISTORY_LIMIT = 200

export function pushMarkdownHistorySnapshot(
  history: MarkdownHistoryState,
  snapshot: MarkdownHistorySnapshot,
  limit: number = MARKDOWN_LIVE_HISTORY_LIMIT
): void {
  const currentEntry = history.entries[history.index]
  if (
    currentEntry
    && currentEntry.value === snapshot.value
    && currentEntry.selection.from === snapshot.selection.from
    && currentEntry.selection.to === snapshot.selection.to
  ) {
    return
  }

  if (history.index < history.entries.length - 1) {
    history.entries.splice(history.index + 1)
  }

  history.entries.push(snapshot)

  if (history.entries.length > limit) {
    history.entries.splice(0, history.entries.length - limit)
  }

  history.index = history.entries.length - 1
}
