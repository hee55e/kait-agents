import { measureTextareaCaretPosition } from './liveMarkdownCaretGeometry'
import { replaceMarkdownRange } from './liveMarkdownSourceTransforms'
import type { AutocompleteState, MarkdownLiveCompletionMatch, MarkdownStudioDocument, MarkdownTextEditResult } from './liveMarkdownTypes'

export function getMarkdownLiveCompletionMatch(
  textBefore: string,
  documents: MarkdownStudioDocument[],
  tags: string[]
): MarkdownLiveCompletionMatch | null {
  const wikiMatch = /\[\[([^\]]*?)$/.exec(textBefore)
  if (wikiMatch) {
    const query = wikiMatch[1].toLowerCase()
    const items = documents
      .filter((item) => item?.name?.toLowerCase().includes(query))
      .slice(0, 10)
      .map((item) => ({
        id: item.id,
        name: item.name,
      }))

    if (items.length > 0 || wikiMatch[1].length === 0) {
      return {
        type: 'wikilink',
        from: textBefore.length - wikiMatch[0].length,
        to: textBefore.length,
        items,
      }
    }
  }

  const tagMatch = /(^|[\s(])#([a-zA-Z가-힣][a-zA-Z0-9가-힣_-]*)?$/.exec(textBefore)
  if (tagMatch) {
    const query = (tagMatch[2] || '').toLowerCase()
    const uniqueTags = [...new Set([
      ...tags,
      ...documents.flatMap((item) => item.tags || []),
    ])]
    const items = uniqueTags
      .filter((item) => item?.toLowerCase().includes(query))
      .slice(0, 10)
      .map((item) => ({ id: item, name: item }))

    if (items.length > 0 || query.length === 0) {
      const prefixLength = (tagMatch[1] || '').length
      return {
        type: 'hashtag',
        from: textBefore.length - tagMatch[0].length + prefixLength,
        to: textBefore.length,
        items,
      }
    }
  }

  return null
}

const MAX_WIKILINK_TRAILING_CLOSERS = 2

// The `[[` keystroke auto-pairs its closers, so the caret sits before `]]` while
// the completion popup is open. The inserted `[[Name]]` carries its own closers;
// without consuming the pending ones the accept produces `[[Name]]]]`.
function getWikiLinkCompletionEndOffset(value: string, to: number): number {
  let end = to
  while (end < value.length && value[end] === ']' && end - to < MAX_WIKILINK_TRAILING_CLOSERS) {
    end += 1
  }
  return end
}

export function applyMarkdownCompletion(
  value: string,
  match: MarkdownLiveCompletionMatch,
  itemName: string
): MarkdownTextEditResult {
  const insert = match.type === 'wikilink'
    ? `[[${itemName}]]`
    : `#${itemName} `
  const replaceTo = match.type === 'wikilink'
    ? getWikiLinkCompletionEndOffset(value, match.to)
    : match.to
  const next = replaceMarkdownRange(value, match.from, replaceTo, insert)
  return {
    ...next,
    selectionFrom: match.from + insert.length,
    selectionTo: match.from + insert.length,
  }
}


export function buildLiveMarkdownAutocompleteState(
  text: string,
  cursorPos: number,
  textarea: HTMLTextAreaElement | null,
  documents: MarkdownStudioDocument[],
  tags: string[]
): AutocompleteState | null {
  if (!textarea) return null
  const match = getMarkdownLiveCompletionMatch(text.slice(0, cursorPos), documents, tags)
  if (!match || match.items.length === 0) return null
  const caret = measureTextareaCaretPosition(textarea, cursorPos)
  return {
    items: match.items,
    match,
    type: match.type,
    position: {
      left: Math.max(12, caret.left + 12),
      top: Math.max(12, caret.top + 36),
    },
  }
}
