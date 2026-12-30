import { MARKDOWN_CLASS_HOOKS } from '../markdownClassHooks'
import { parseDisplayMathBlock, parseMarkdownTable } from '../parser/blockStructures'
import { renderMarkdownMathElementHtml } from '../mathRendering'
import {
  renderLiveCollapsedBlockSourceHtml,
  renderLiveDisplayMathHtml,
} from './liveMarkdownBlockProjection'
import {
  LIVE_CARET_MARKER,
  LIVE_CARET_PLACEHOLDER,
  convertInlineMarkdownToHtml,
  escapeHtml,
  injectLiveCaretMarkerHtml,
  renderGhostPrefixedHtml,
  renderGhostPrefixWithMarker,
  renderLiveSyntaxGhost,
  renderLiveSyntaxVisible,
  renderVisibleLineHtml,
} from './liveMarkdownInlineProjection'
import { isFenceLine, normalizeMarkdown } from './liveMarkdownSourceTransforms'
import {
  buildLiveMarkdownLineSelectionRanges,
  insertLiveSelectionMarkers,
} from './liveMarkdownSelectionProjection'
import type { LiveMarkdownLineSelectionRange, LiveMarkdownSelectionRange, MarkdownLivePreviewLine } from './liveMarkdownTypes'
import { getLiveMarkdownLineMetric } from './liveMarkdownLineMetrics'
import { projectLiveTable } from './liveMarkdownTableProjection'
import { renderLiveTableBlockHtml } from './liveMarkdownTableHtml'

function isHeadingLine(line: string): boolean {
  return /^(#{1,6})\s+/.test(line)
}

function isBulletLine(line: string): boolean {
  return /^(\s*)[-*]\s+/.test(line)
}

function isTaskLine(line: string): boolean {
  return /^(\s*)[-*]\s+\[(?: |x|X)\]\s+/.test(line)
}

function isOrderedLine(line: string): boolean {
  return /^(\s*)\d+\.\s+/.test(line)
}

function isBlockquoteLine(line: string): boolean {
  return /^(\s*)>\s?/.test(line)
}

function isHorizontalRuleLine(line: string): boolean {
  return /^(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line.trim())
}

function parseSingleLineDisplayMath(line: string): string | null {
  const parsed = parseDisplayMathBlock([line], 0)
  if (!parsed || parsed.endIndex !== 1) return null
  return parsed.latex
}

function insertCaretMarker(text: string, column: number | null): string {
  if (column === null) return text
  const safeColumn = Math.max(0, Math.min(column, text.length))
  return `${text.slice(0, safeColumn)}${LIVE_CARET_MARKER}${text.slice(safeColumn)}`
}

function insertLiveEditorMarkers(
  text: string,
  caretColumn: number | null,
  selectionRange?: LiveMarkdownLineSelectionRange,
): string {
  return insertCaretMarker(insertLiveSelectionMarkers(text, selectionRange), caretColumn)
}

function renderRawLineHtml(
  line: string,
  caretColumn: number | null,
  selectionRange?: LiveMarkdownLineSelectionRange,
): string {
  return renderVisibleLineHtml(insertLiveEditorMarkers(line, caretColumn, selectionRange))
}

function splitPrefixedLine(
  prefix: string,
  body: string,
  caretColumn: number | null,
  selectionRange?: LiveMarkdownLineSelectionRange,
): { body: string; bodySelectionRange?: LiveMarkdownLineSelectionRange; prefix: string; prefixSelectionRange?: LiveMarkdownLineSelectionRange } {
  const prefixSelectionRange = selectionRange
    ? {
        startColumn: Math.min(prefix.length, selectionRange.startColumn),
        endColumn: Math.min(prefix.length, selectionRange.endColumn),
        fullLine: false,
      }
    : undefined
  const bodySelectionRange = selectionRange && selectionRange.endColumn > prefix.length
    ? {
        startColumn: Math.max(0, selectionRange.startColumn - prefix.length),
        endColumn: Math.max(0, selectionRange.endColumn - prefix.length),
        fullLine: selectionRange.fullLine,
      }
    : undefined

  return {
    prefix: caretColumn !== null && caretColumn <= prefix.length
      ? insertCaretMarker(prefix, caretColumn)
      : prefix,
    body: caretColumn !== null && caretColumn > prefix.length
      ? insertCaretMarker(body, caretColumn - prefix.length)
      : body,
    prefixSelectionRange: prefixSelectionRange && prefixSelectionRange.startColumn < prefixSelectionRange.endColumn
      ? prefixSelectionRange
      : undefined,
    bodySelectionRange: bodySelectionRange && bodySelectionRange.startColumn < bodySelectionRange.endColumn
      ? bodySelectionRange
      : undefined,
  }
}

function renderInlineLineHtml(
  line: string,
  active: boolean,
  caretColumn: number | null = null,
  selectionRange?: LiveMarkdownLineSelectionRange,
): string {
  const source = insertLiveEditorMarkers(line, caretColumn, selectionRange)
  return convertInlineMarkdownToHtml(
    source,
    active ? { syntaxVisibility: 'visible' } : { preserveSyntaxGeometry: true }
  )
}

function renderPrefixedInlineHtml(
  prefix: string,
  body: string,
  active: boolean,
  caretColumn: number | null,
  selectionRange?: LiveMarkdownLineSelectionRange,
): string {
  if (active) {
    const split = splitPrefixedLine(prefix, body, caretColumn, selectionRange)
    const prefixHtml = renderLiveSyntaxVisible(insertLiveSelectionMarkers(split.prefix, split.prefixSelectionRange))
    return `${prefixHtml}${renderInlineLineHtml(split.body, true, null, split.bodySelectionRange) || '&nbsp;'}`
  }

  return renderGhostPrefixedHtml(prefix, renderInlineLineHtml(body, false))
}

export function markdownToLiveHtml(markdown: string): string {
  const text = normalizeMarkdown(markdown)
  if (!text.trim()) return '<p><br></p>'

  const lines = text.split('\n')
  const blocks: string[] = []
  let index = 0

  while (index < lines.length) {
    const line = lines[index]
    const codeFenceMatch = /^```([\w-]*)\s*$/.exec(line)
    if (codeFenceMatch) {
      const language = codeFenceMatch[1] || ''
      const bodyLines: string[] = []
      index += 1
      while (index < lines.length && !/^```/.test(lines[index])) {
        bodyLines.push(lines[index])
        index += 1
      }
      if (index < lines.length && /^```/.test(lines[index])) {
        index += 1
      }
      const escapedBody = escapeHtml(bodyLines.join('\n').replaceAll(LIVE_CARET_MARKER, LIVE_CARET_PLACEHOLDER))
      blocks.push(
        `<pre${language ? ` data-language="${escapeHtml(language)}"` : ''}><code>${injectLiveCaretMarkerHtml(escapedBody)}</code></pre>`
      )
      continue
    }

    const displayMath = parseDisplayMathBlock(lines, index)
    if (displayMath) {
      blocks.push(renderMarkdownMathElementHtml(displayMath.latex, { displayMode: true }))
      index = displayMath.endIndex
      continue
    }

    const table = parseMarkdownTable(lines, index)
    if (table) {
      blocks.push(renderLiveTableBlockHtml(table, lines.slice(index, table.endIndex).join('\n')))
      index = table.endIndex
      continue
    }

    if (isHorizontalRuleLine(line)) {
      blocks.push('<hr />')
      index += 1
      continue
    }

    const headingMatch = /^(#{1,6})\s+(.*)$/.exec(line)
    if (headingMatch) {
      const level = headingMatch[1].length
      blocks.push(`<h${level}>${convertInlineMarkdownToHtml(headingMatch[2])}</h${level}>`)
      index += 1
      continue
    }

    if (isBlockquoteLine(line)) {
      const quoteLines: string[] = []
      while (index < lines.length && isBlockquoteLine(lines[index])) {
        quoteLines.push(lines[index].replace(/^(\s*)>\s?/, '$1'))
        index += 1
      }
      blocks.push(`<blockquote>${convertInlineMarkdownToHtml(quoteLines.join('\n'))}</blockquote>`)
      continue
    }

    if (isTaskLine(line)) {
      const items: string[] = []
      while (index < lines.length && isTaskLine(lines[index])) {
        const match = /^(\s*)[-*]\s+\[( |x|X)\]\s+(.*)$/.exec(lines[index])
        if (!match) break
        const checked = match[2].toLowerCase() === 'x'
        items.push(
          `<li data-task-item="true"><label><input type="checkbox"${checked ? ' checked' : ''} disabled />${convertInlineMarkdownToHtml(match[3])}</label></li>`
        )
        index += 1
      }
      blocks.push(`<ul data-task-list="true">${items.join('')}</ul>`)
      continue
    }

    if (isBulletLine(line)) {
      const items: string[] = []
      while (index < lines.length && isBulletLine(lines[index]) && !isTaskLine(lines[index])) {
        items.push(`<li>${convertInlineMarkdownToHtml(lines[index].replace(/^(\s*)[-*]\s+/, ''))}</li>`)
        index += 1
      }
      blocks.push(`<ul>${items.join('')}</ul>`)
      continue
    }

    if (isOrderedLine(line)) {
      const items: string[] = []
      while (index < lines.length && isOrderedLine(lines[index])) {
        items.push(`<li>${convertInlineMarkdownToHtml(lines[index].replace(/^(\s*)\d+\.\s+/, ''))}</li>`)
        index += 1
      }
      blocks.push(`<ol>${items.join('')}</ol>`)
      continue
    }

    if (!line.trim()) {
      blocks.push('<p><br></p>')
      index += 1
      continue
    }

    const paragraphLines: string[] = []
    while (
      index < lines.length
      && lines[index].trim()
      && !isHeadingLine(lines[index])
      && !isBulletLine(lines[index])
      && !isOrderedLine(lines[index])
      && !isTaskLine(lines[index])
      && !isBlockquoteLine(lines[index])
      && !isFenceLine(lines[index])
      && !parseMarkdownTable(lines, index)
      && !isHorizontalRuleLine(lines[index])
    ) {
      paragraphLines.push(lines[index])
      index += 1
    }
    blocks.push(`<p>${convertInlineMarkdownToHtml(paragraphLines.join('\n'))}</p>`)
  }

  return blocks.join('')
}

function renderMarkdownPreviewLine(
  line: string,
  active: boolean,
  insideCodeFence: boolean,
  caretColumn: number | null,
  selectionRange?: LiveMarkdownLineSelectionRange,
): MarkdownLivePreviewLine {
  const fenceMatch = /^```([\w-]*)\s*$/.exec(line)
  const singleLineDisplayMath = parseSingleLineDisplayMath(line)
  const headingMatch = /^(#{1,6})\s+(.*)$/.exec(line)
  const taskMatch = /^(\s*)[-*]\s+\[( |x|X)\]\s+(.*)$/.exec(line)
  const bulletMatch = /^(\s*)[-*]\s+(.*)$/.exec(line)
  const orderedMatch = /^(\s*)(\d+\.)\s+(.*)$/.exec(line)
  const blockquoteMatch = /^(\s*(?:>\s*)+)(.*)$/.exec(line)

  if (insideCodeFence && !isFenceLine(line)) {
    return {
      active,
      html: renderRawLineHtml(line, caretColumn, selectionRange),
      kind: 'code',
    }
  }

  if (fenceMatch) {
    return {
      active,
      html: renderRawLineHtml(line, caretColumn, selectionRange),
      kind: 'code-fence',
    }
  }

  if (headingMatch) {
    return {
      active,
      depth: headingMatch[1].length,
      html: renderPrefixedInlineHtml(`${headingMatch[1]} `, headingMatch[2], active, caretColumn, selectionRange),
      kind: 'heading',
    }
  }

  if (taskMatch) {
    if (active) {
      return {
        active: true,
        html: renderPrefixedInlineHtml(`${taskMatch[1]}- [${taskMatch[2]}] `, taskMatch[3], true, caretColumn, selectionRange),
        kind: 'task',
      }
    }
    const indent = taskMatch[1].replace(/ /g, '&nbsp;')
    const checked = taskMatch[2].toLowerCase() === 'x'
    return {
      active: false,
      html: `${indent}${renderGhostPrefixWithMarker(
        `- [${taskMatch[2]}] `,
        `<span class="${MARKDOWN_CLASS_HOOKS.checkbox} inline-flex select-none ${checked ? 'text-emerald-400' : 'text-ide-muted'}">${checked ? '☑' : '☐'}</span>`,
        renderInlineLineHtml(taskMatch[3], false)
      )}`,
      kind: 'task',
    }
  }

  if (bulletMatch) {
    if (active) {
      return {
        active: true,
        html: renderPrefixedInlineHtml(`${bulletMatch[1]}- `, bulletMatch[2], true, caretColumn, selectionRange),
        kind: 'bullet',
      }
    }
    const indent = bulletMatch[1].replace(/ /g, '&nbsp;')
    return {
      active: false,
      html: `${indent}${renderGhostPrefixWithMarker(
        '- ',
        '<span class="inline-flex select-none text-ide-muted">•</span>',
        renderInlineLineHtml(bulletMatch[2], false)
      )}`,
      kind: 'bullet',
    }
  }

  if (orderedMatch) {
    if (active) {
      return {
        active: true,
        html: renderPrefixedInlineHtml(`${orderedMatch[1]}${orderedMatch[2]} `, orderedMatch[3], true, caretColumn, selectionRange),
        kind: 'ordered',
      }
    }
    const indent = orderedMatch[1].replace(/ /g, '&nbsp;')
    return {
      active: false,
      html: `${indent}${renderGhostPrefixWithMarker(
        `${orderedMatch[2]} `,
        `<span class="inline-flex select-none tabular-nums text-ide-muted">${escapeHtml(orderedMatch[2])}</span>`,
        renderInlineLineHtml(orderedMatch[3], false)
      )}`,
      kind: 'ordered',
    }
  }

  if (blockquoteMatch) {
    return {
      active,
      html: renderPrefixedInlineHtml(blockquoteMatch[1], blockquoteMatch[2], active, caretColumn, selectionRange),
      kind: 'blockquote',
    }
  }

  if (singleLineDisplayMath) {
    return {
      active,
      html: renderRawLineHtml(line, caretColumn, selectionRange),
      kind: 'math',
    }
  }

  if (isHorizontalRuleLine(line)) {
    if (active) {
      return {
        active: true,
        html: renderRawLineHtml(line, caretColumn, selectionRange),
        kind: 'rule',
      }
    }
    return {
      active: false,
      html: `<span data-live-hr="true" class="relative block h-full w-full">${renderLiveSyntaxGhost(line)}<span aria-hidden="true" class="pointer-events-none absolute inset-x-0 top-1/2 -translate-y-1/2 border-t border-ide-border/70"></span></span>`,
      kind: 'rule',
    }
  }

  if (/^---\s*$/.test(line.trim())) {
    return {
      active,
      html: renderRawLineHtml(line, caretColumn, selectionRange),
      kind: 'frontmatter',
    }
  }

  if (/^\[\^[^\]]+\]:/.test(line)) {
    return {
      active,
      html: renderRawLineHtml(line, caretColumn, selectionRange),
      kind: 'footnote-definition',
    }
  }

  if (/^\[[^\]^\n]+\]:\s+\S/.test(line)) {
    return {
      active,
      html: renderRawLineHtml(line, caretColumn, selectionRange),
      kind: 'reference-definition',
    }
  }

  if (/^\s*>\s*\[![A-Za-z][A-Za-z0-9_-]*\]/.test(line)) {
    return {
      active,
      html: renderRawLineHtml(line, caretColumn, selectionRange),
      kind: 'callout',
    }
  }

  if (/^\s*<([A-Za-z][\w:-]*)(?:\s|>|$)/.test(line) && !/^\s*<br\s*\/?>\s*$/i.test(line)) {
    return {
      active,
      html: renderRawLineHtml(line, caretColumn, selectionRange),
      kind: 'html',
    }
  }

  if (!line.length) {
    return {
      active,
      html: active ? renderRawLineHtml(line, caretColumn, selectionRange) : '&nbsp;',
      kind: 'empty',
    }
  }

  return {
    active,
    html: renderInlineLineHtml(line, active, active ? caretColumn : null, active ? selectionRange : undefined),
    kind: 'paragraph',
  }
}

function findDisplayMathRangeAtLine(lines: string[], lineIndex: number): { start: number; end: number; latex: string } | null {
  for (let index = 0; index < lines.length; index += 1) {
    const block = parseDisplayMathBlock(lines, index)
    if (!block) continue

    const range = { start: index, end: Math.max(index, block.endIndex - 1), latex: block.latex }
    if (lineIndex >= range.start && lineIndex <= range.end) {
      return range
    }

    index = range.end
  }

  return null
}

export function buildMarkdownLivePreviewLines(
  markdown: string,
  activeLineRange: { start: number; end: number },
  caretOffset: number | null = null,
  selectionRange: LiveMarkdownSelectionRange | null = null,
): MarkdownLivePreviewLine[] {
  const normalized = normalizeMarkdown(markdown)
  const lines = normalized.length > 0 ? normalized.split('\n') : ['']
  const rendered: MarkdownLivePreviewLine[] = []
  const selectionRanges = buildLiveMarkdownLineSelectionRanges(markdown, selectionRange)
  let insideCodeFence = false
  let lineOffset = 0

  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index]
    const active = index >= activeLineRange.start && index <= activeLineRange.end
    const lineEndOffset = lineOffset + line.length
    const caretColumn = caretOffset !== null && caretOffset >= lineOffset && caretOffset <= lineEndOffset
      ? caretOffset - lineOffset
      : null
    const lineSelectionRange = selectionRanges[index]
    const isSourceEditingLine = active && (caretColumn !== null || Boolean(lineSelectionRange))

    if (!insideCodeFence) {
      const tableProjection = projectLiveTable({
        active,
        caretColumn,
        caretOffset,
        index,
        isSourceEditingLine,
        line,
        lineOffset,
        lineSelectionRange,
        lines,
        rendered,
        selectionRange,
      })
      if (tableProjection) {
        index = tableProjection.consumedUntilIndex
        lineOffset = tableProjection.lineOffset
        continue
      }
    }

    if (!insideCodeFence) {
      const displayMathRange = findDisplayMathRangeAtLine(lines, index)
      if (displayMathRange) {
        const previewLine: MarkdownLivePreviewLine = {
          active,
          html: isSourceEditingLine
            ? renderRawLineHtml(line, caretColumn, lineSelectionRange)
            : index === displayMathRange.start
              ? renderLiveDisplayMathHtml(displayMathRange.latex, lines.slice(displayMathRange.start, displayMathRange.end + 1).join('\n'))
              : renderLiveCollapsedBlockSourceHtml(line),
          kind: 'math',
        }
        if (lineSelectionRange) previewLine.selectionRange = lineSelectionRange
        previewLine.lineMetric = getLiveMarkdownLineMetric(previewLine)
        rendered.push(previewLine)
        lineOffset = lineEndOffset + 1
        continue
      }
    }

    const previewLine = renderMarkdownPreviewLine(line, active, insideCodeFence, caretColumn, lineSelectionRange)
    if (lineSelectionRange) previewLine.selectionRange = lineSelectionRange
    previewLine.lineMetric = getLiveMarkdownLineMetric(previewLine)
    rendered.push(previewLine)
    if (isFenceLine(line)) {
      insideCodeFence = !insideCodeFence
    }
    lineOffset = lineEndOffset + 1
  }

  return rendered
}
