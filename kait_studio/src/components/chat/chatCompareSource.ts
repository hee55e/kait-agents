import { parser } from '@lezer/markdown'
import { parseRichMediaBlock } from '../common/markdown/richMedia'
import { parsePrivatePortfolioRef } from '../viewport/slots/board/compareEvidence'

export function readPersistedCompareMarkdown(content: unknown): string | undefined {
  const parts = Array.isArray(content) ? content.filter(part => part?.type === 'text') : null
  const text = parts?.length === 1 ? parts[0].text : content
  return typeof text === 'string' && text.length <= 1_000_000 && text.includes('```kait-media') ? text : undefined
}

export function findChatCompareSources(markdown: string, chatAiId: string) {
  const text = markdown.replace(/\r\n?/g, '\n')
  let blockIndex = 0
  const sources: { blockIndex: number; sourceRefs: [string, string]; labels: [string, string] }[] = []
  // Count top-level exact info/markup tokens, even malformed or non-compare payloads.
  // Never count nested media or fences inside other code blocks.
  for (let node = parser.parse(text).topNode.firstChild; node; node = node.nextSibling) {
    if (node.name !== 'FencedCode') continue
    const open = node.firstChild
    const close = node.lastChild
    const openingLineEnd = text.indexOf('\n', node.from)
    const openingLine = text.slice(node.from, openingLineEnd < 0 ? node.to : openingLineEnd)
    if (!open || text.slice(open.from, open.to) !== '```' || openingLine !== '```kait-media') continue
    const index = blockIndex++
    if (!close || close === open || close.name !== 'CodeMark' || text.slice(close.from, close.to) !== '```') continue
    const json = text.slice(openingLineEnd + 1, text.lastIndexOf('\n', close.from) + 1)
    if (json.length > 32_000) continue
    const block = parseRichMediaBlock(json)
    if (block?.version !== 2 || block.layout !== 'compare') continue
    const [left, right] = block.items
    // `compare` declares `requiresItemImage`, so a parsed compare item always carries one; the
    // guard states that invariant explicitly instead of asserting it away.
    if (!left?.label || !right?.label || !left.image || !right.image || left.image === right.image) continue
    if ([left.image, right.image].some(ref => parsePrivatePortfolioRef(ref)?.aiId !== chatAiId)) continue
    sources.push({ blockIndex: index, sourceRefs: [left.image, right.image], labels: [left.label, right.label] })
  }
  return sources
}
