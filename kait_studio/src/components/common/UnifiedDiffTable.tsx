import clsx from 'clsx'
import { useCallback, useMemo, useRef, type CSSProperties } from 'react'

import { tokenizeCodeLineForDisplay, type CodeSyntaxTokenKind } from '../../utils/codeSyntaxTokens'
import { buildUnifiedDiffRows, type DiffDisplayRow, type DiffRowTone } from '../../utils/diff'
import { getLanguageFromPath } from '../../utils/languageMapping'
import VirtualizedList from './VirtualizedList'

const DIFF_ROW_TONE_CLASSNAMES: Record<
  DiffRowTone,
  { row: string; marker: string; oldNumber: string; newNumber: string; content: string }
> = {
  meta: {
    row: 'bg-[color:var(--diff-appearance-editor-background,var(--bg-primary))]',
    marker: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
    oldNumber: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
    newNumber: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
    content: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
  },
  hunk: {
    row: 'bg-[color:var(--diff-appearance-unchanged-region-background,color-mix(in_oklch,var(--accent-primary)_8%,transparent))]',
    marker: 'text-[color:var(--diff-appearance-moved-border,var(--accent-primary))]',
    oldNumber: 'text-[color:var(--diff-appearance-moved-border,var(--accent-primary))]',
    newNumber: 'text-[color:var(--diff-appearance-moved-border,var(--accent-primary))]',
    content: 'text-[color:var(--diff-appearance-moved-border,var(--accent-primary))]',
  },
  context: {
    row: 'bg-[color:var(--diff-appearance-editor-background,var(--bg-primary))]',
    marker: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
    oldNumber: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
    newNumber: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
    content: 'text-[color:var(--diff-appearance-editor-foreground,var(--text-primary))]',
  },
  add: {
    row: 'bg-[color:var(--diff-appearance-inserted-line-background,color-mix(in_oklch,var(--accent-success)_16%,transparent))]',
    marker: 'text-[color:var(--diff-appearance-inserted-base-color,var(--accent-success))]',
    oldNumber: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
    newNumber: 'text-[color:var(--diff-appearance-inserted-base-color,var(--accent-success))]',
    content: 'text-[color:var(--diff-appearance-editor-foreground,var(--text-primary))]',
  },
  remove: {
    row: 'bg-[color:var(--diff-appearance-removed-line-background,color-mix(in_oklch,var(--accent-error)_16%,transparent))]',
    marker: 'text-[color:var(--diff-appearance-removed-base-color,var(--accent-error))]',
    oldNumber: 'text-[color:var(--diff-appearance-removed-base-color,var(--accent-error))]',
    newNumber: 'text-[color:var(--diff-appearance-editor-muted-foreground,var(--text-muted))]',
    content: 'text-[color:var(--diff-appearance-editor-foreground,var(--text-primary))]',
  },
}

const DIFF_TABLE_BASE_STYLE = {
  '--diff-appearance-editor-background': 'color-mix(in oklab, var(--bg-primary) 94%, var(--bg-elevated) 6%)',
  '--diff-appearance-editor-foreground': 'var(--text-primary)',
  '--diff-appearance-editor-muted-foreground': 'var(--text-muted)',
  '--diff-appearance-inserted-base-color': 'var(--accent-success)',
  '--diff-appearance-removed-base-color': 'var(--accent-error)',
  '--diff-appearance-inserted-line-background': 'color-mix(in oklab, var(--accent-success) 16%, transparent)',
  '--diff-appearance-removed-line-background': 'color-mix(in oklab, var(--accent-error) 16%, transparent)',
  '--diff-appearance-unchanged-region-background': 'color-mix(in oklab, var(--accent-primary) 8%, transparent)',
  '--diff-appearance-moved-border': 'var(--accent-primary)',
  '--diff-code-keyword': '#ff8a4c',
  '--diff-code-string': '#6ee7b7',
  '--diff-code-number': '#fbbf24',
  '--diff-code-comment': '#7f8ea3',
  '--diff-code-function': '#7dd3fc',
  '--diff-code-type': '#c4b5fd',
  '--diff-code-property': '#93c5fd',
  '--diff-code-operator': '#f0b7a4',
  '--diff-code-punctuation': '#aeb7c5',
  '--diff-code-constant': '#f9a8d4',
  '--diff-code-tag': '#f472b6',
  '--diff-code-attribute': '#fdba74',
} satisfies Record<`--${string}`, string>

const INLINE_DIFF_SYNTAX_HIGHLIGHT_ROW_LIMIT = 96
const INLINE_DIFF_SYNTAX_HIGHLIGHT_CHAR_LIMIT = 24_000

const DIFF_TABLE_CSS = `
.kait-unified-diff-table {
  background: var(--diff-appearance-editor-background);
  color: var(--diff-appearance-editor-foreground);
  --diff-code-font-mono: var(--font-mono);
  font-family: var(--diff-code-font-mono);
  font-variant-ligatures: none;
  text-rendering: optimizeLegibility;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
}
.kait-unified-diff-row {
  grid-template-columns: 18px 48px 48px minmax(0, 1fr);
  border-left: 2px solid transparent;
  font-family: var(--diff-code-font-mono);
}
.kait-unified-diff-row--add {
  border-left-color: color-mix(in oklab, var(--diff-appearance-inserted-base-color) 72%, transparent);
}
.kait-unified-diff-row--remove {
  border-left-color: color-mix(in oklab, var(--diff-appearance-removed-base-color) 72%, transparent);
}
.kait-unified-diff-row--hunk {
  border-left-color: color-mix(in oklab, var(--diff-appearance-moved-border) 64%, transparent);
}
.kait-unified-diff-row__marker {
  opacity: 0.95;
}
.kait-unified-diff-row__line-number {
  user-select: none;
  color: var(--diff-appearance-editor-muted-foreground);
  opacity: 0.72;
}
.kait-unified-diff-row__line-number--active {
  opacity: 0.98;
}
.kait-unified-diff-row__content {
  color: var(--diff-appearance-editor-foreground);
}
.kait-unified-diff-row--add .kait-unified-diff-row__content,
.kait-unified-diff-row--remove .kait-unified-diff-row__content {
  color: var(--diff-appearance-editor-foreground);
}
.kait-unified-diff-token--keyword { color: var(--diff-code-keyword); font-weight: 600; }
.kait-unified-diff-token--string { color: var(--diff-code-string); }
.kait-unified-diff-token--number { color: var(--diff-code-number); }
.kait-unified-diff-token--comment { color: var(--diff-code-comment); font-style: italic; }
.kait-unified-diff-token--function { color: var(--diff-code-function); }
.kait-unified-diff-token--type { color: var(--diff-code-type); }
.kait-unified-diff-token--property { color: var(--diff-code-property); }
.kait-unified-diff-token--operator { color: var(--diff-code-operator); }
.kait-unified-diff-token--punctuation { color: var(--diff-code-punctuation); }
.kait-unified-diff-token--constant { color: var(--diff-code-constant); }
.kait-unified-diff-token--tag { color: var(--diff-code-tag); }
.kait-unified-diff-token--attribute { color: var(--diff-code-attribute); }
.kait-unified-diff-row--meta,
.kait-unified-diff-row--hunk {
  font-weight: 500;
}
.kait-unified-diff-table__hidden-count {
  background: color-mix(in oklab, var(--diff-appearance-editor-background) 92%, var(--bg-elevated) 8%);
}
`

let diffTableStyleInjected = false

function ensureDiffTableStyle(): void {
  if (diffTableStyleInjected || typeof document === 'undefined') return
  const style = document.createElement('style')
  style.setAttribute('data-kait-unified-diff-table', 'true')
  style.textContent = DIFF_TABLE_CSS
  document.head.appendChild(style)
  diffTableStyleInjected = true
}

export interface UnifiedDiffTableProps {
  diff: string
  rows?: DiffDisplayRow[]
  className?: string
  rowClassName?: string
  appearanceVars?: Record<`--${string}`, string>
  /**
   * Caps inline rows so large diffs do not create thousands of DOM nodes inside chat.
   * The complete diff remains available through callers that open the full file view.
   */
  maxRows?: number
  /**
   * Keeps the complete row set scrollable while mounting only visible rows.
   * Use this for fixed-height/full-height diff surfaces, not unconstrained inline chat snippets.
   */
  virtualized?: boolean
  virtualizeThreshold?: number
  virtualRowHeight?: number
  virtualOverscan?: number
  onShowFullDiff?: () => void
  showFullDiffLabel?: string
  language?: string
  filePath?: string | null
  /**
   * `auto` keeps syntax highlighting for focused diffs, but falls back to plain text
   * when an inline table is large enough that token spans dominate DOM/style work.
   */
  syntaxHighlight?: boolean | 'auto'
  syntaxHighlightRowLimit?: number
  syntaxHighlightCharLimit?: number
}

function pickAppearanceVar(
  appearanceVars: Record<`--${string}`, string> | undefined,
  key: `--${string}`,
): string | undefined {
  return appearanceVars?.[key]
}

const DIFF_SYNTAX_TOKEN_VARIABLES: Record<Exclude<CodeSyntaxTokenKind, 'plain'>, `--${string}`> = {
  keyword: '--diff-code-keyword',
  string: '--diff-code-string',
  number: '--diff-code-number',
  comment: '--diff-code-comment',
  function: '--diff-code-function',
  type: '--diff-code-type',
  property: '--diff-code-property',
  operator: '--diff-code-operator',
  punctuation: '--diff-code-punctuation',
  constant: '--diff-code-constant',
  tag: '--diff-code-tag',
  attribute: '--diff-code-attribute',
}

function buildSyntaxTokenStyle(
  kind: CodeSyntaxTokenKind,
  appearanceVars?: Record<`--${string}`, string>
): CSSProperties | undefined {
  if (kind === 'plain') return undefined
  const color = pickAppearanceVar(appearanceVars, DIFF_SYNTAX_TOKEN_VARIABLES[kind])
  return color ? { color } : undefined
}

function resolveDiffLanguage(language: string | undefined, filePath: string | null | undefined): string {
  return language || getLanguageFromPath(filePath, 'plaintext')
}

function buildAppearanceStyles(
  tone: DiffRowTone,
  appearanceVars?: Record<`--${string}`, string>
): {
  row?: CSSProperties
  marker?: CSSProperties
  oldNumber?: CSSProperties
  newNumber?: CSSProperties
  content?: CSSProperties
} {
  const mergedVars = appearanceVars || DIFF_TABLE_BASE_STYLE

  const muted = pickAppearanceVar(mergedVars, '--diff-appearance-editor-muted-foreground')
  const foreground = pickAppearanceVar(mergedVars, '--diff-appearance-editor-foreground')
  const insertedBase = pickAppearanceVar(mergedVars, '--diff-appearance-inserted-base-color')
  const removedBase = pickAppearanceVar(mergedVars, '--diff-appearance-removed-base-color')
  const insertedLine = pickAppearanceVar(mergedVars, '--diff-appearance-inserted-line-background')
  const removedLine = pickAppearanceVar(mergedVars, '--diff-appearance-removed-line-background')
  const unchanged = pickAppearanceVar(mergedVars, '--diff-appearance-unchanged-region-background')
  const moved = pickAppearanceVar(mergedVars, '--diff-appearance-moved-border')

  switch (tone) {
    case 'meta':
      return {
        marker: muted ? { color: muted } : undefined,
        oldNumber: muted ? { color: muted } : undefined,
        newNumber: muted ? { color: muted } : undefined,
        content: muted ? { color: muted } : undefined,
      }
    case 'hunk':
      return {
        row: unchanged ? { backgroundColor: unchanged } : undefined,
        marker: moved ? { color: moved } : undefined,
        oldNumber: moved ? { color: moved } : undefined,
        newNumber: moved ? { color: moved } : undefined,
        content: moved ? { color: moved } : undefined,
      }
    case 'context':
      return {
        marker: muted ? { color: muted } : undefined,
        oldNumber: muted ? { color: muted } : undefined,
        newNumber: muted ? { color: muted } : undefined,
        content: foreground ? { color: foreground } : undefined,
      }
    case 'add':
      return {
        row: insertedLine ? { backgroundColor: insertedLine } : undefined,
        marker: insertedBase ? { color: insertedBase } : undefined,
        oldNumber: muted ? { color: muted } : undefined,
        newNumber: insertedBase ? { color: insertedBase } : undefined,
        content: foreground ? { color: foreground } : undefined,
      }
    case 'remove':
      return {
        row: removedLine ? { backgroundColor: removedLine } : undefined,
        marker: removedBase ? { color: removedBase } : undefined,
        oldNumber: removedBase ? { color: removedBase } : undefined,
        newNumber: muted ? { color: muted } : undefined,
        content: foreground ? { color: foreground } : undefined,
      }
    default:
      return {}
  }
}

function normalizeMaxRows(maxRows: number | undefined): number | null {
  if (typeof maxRows !== 'number' || !Number.isFinite(maxRows)) return null
  const normalized = Math.floor(maxRows)
  return normalized > 0 ? normalized : null
}

function normalizePositiveLimit(value: number | undefined, fallback: number): number {
  if (typeof value !== 'number') return fallback
  if (value === Number.POSITIVE_INFINITY) return value
  if (!Number.isFinite(value)) return fallback
  const normalized = Math.floor(value)
  return normalized > 0 ? normalized : fallback
}

function isSyntaxHighlightableDiffRow(row: DiffDisplayRow): boolean {
  return row.tone !== 'meta' && row.tone !== 'hunk'
}

function compactMiddle(value: string, maxLength: number): string {
  if (value.length <= maxLength) return value
  if (maxLength <= 3) return value.slice(0, maxLength)
  const headLength = Math.max(1, Math.ceil((maxLength - 1) * 0.58))
  const tailLength = Math.max(1, maxLength - headLength - 1)
  return `${value.slice(0, headLength)}…${value.slice(-tailLength)}`
}

function displayDiffMetaContent(value: string): string {
  const match = /^(---|\+\+\+|diff --git)\s+(.+)$/.exec(value)
  if (!match) return value
  const prefix = match[1]
  const rest = match[2]
  const maxRestLength = prefix === 'diff --git' ? 128 : 96
  return `${prefix} ${compactMiddle(rest, maxRestLength)}`
}

export function UnifiedDiffTable({
  diff,
  rows,
  className,
  rowClassName,
  appearanceVars,
  maxRows,
  virtualized = false,
  virtualizeThreshold = 96,
  virtualRowHeight = 24,
  virtualOverscan = 12,
  onShowFullDiff,
  showFullDiffLabel = 'Open full diff',
  language,
  filePath,
  syntaxHighlight = 'auto',
  syntaxHighlightRowLimit,
  syntaxHighlightCharLimit,
}: UnifiedDiffTableProps) {
  ensureDiffTableStyle()
  const scrollContainerRef = useRef<HTMLDivElement | null>(null)
  const effectiveRows = useMemo(
    () => rows ?? buildUnifiedDiffRows(diff),
    [diff, rows]
  )
  const visibleRows = useMemo(() => {
    const rowLimit = normalizeMaxRows(maxRows)
    if (!rowLimit || effectiveRows.length <= rowLimit) return effectiveRows
    return effectiveRows.slice(0, rowLimit)
  }, [effectiveRows, maxRows])
  const hiddenRowCount = effectiveRows.length - visibleRows.length
  const mergedAppearanceVars = useMemo(
    () => ({ ...DIFF_TABLE_BASE_STYLE, ...(appearanceVars || {}) }),
    [appearanceVars]
  )
  const appearanceByTone = useMemo(() => ({
    meta: buildAppearanceStyles('meta', mergedAppearanceVars),
    hunk: buildAppearanceStyles('hunk', mergedAppearanceVars),
    context: buildAppearanceStyles('context', mergedAppearanceVars),
    add: buildAppearanceStyles('add', mergedAppearanceVars),
    remove: buildAppearanceStyles('remove', mergedAppearanceVars),
  }), [mergedAppearanceVars])
  const resolvedLanguage = useMemo(
    () => resolveDiffLanguage(language, filePath),
    [filePath, language]
  )

  const syntaxHighlightStats = useMemo(() => {
    let rowCount = 0
    let charCount = 0
    for (const row of visibleRows) {
      if (!isSyntaxHighlightableDiffRow(row)) continue
      rowCount += 1
      charCount += row.content.length
    }
    return { rowCount, charCount }
  }, [visibleRows])
  const shouldRenderSyntaxTokens = useMemo(() => {
    if (syntaxHighlight === false) return false
    if (syntaxHighlight === true) return true

    const rowLimit = normalizePositiveLimit(
      syntaxHighlightRowLimit,
      virtualized ? Number.POSITIVE_INFINITY : INLINE_DIFF_SYNTAX_HIGHLIGHT_ROW_LIMIT
    )
    const charLimit = normalizePositiveLimit(
      syntaxHighlightCharLimit,
      virtualized ? Number.POSITIVE_INFINITY : INLINE_DIFF_SYNTAX_HIGHLIGHT_CHAR_LIMIT
    )

    return syntaxHighlightStats.rowCount <= rowLimit && syntaxHighlightStats.charCount <= charLimit
  }, [syntaxHighlight, syntaxHighlightCharLimit, syntaxHighlightRowLimit, syntaxHighlightStats, virtualized])

  const renderCodeContent = useCallback((row: DiffDisplayRow) => {
    const rowContent = row.tone === 'meta' ? displayDiffMetaContent(row.content) : row.content
    if (row.tone === 'meta' || row.tone === 'hunk' || !shouldRenderSyntaxTokens) return rowContent || ' '
    const tokens = tokenizeCodeLineForDisplay(rowContent, resolvedLanguage)
    if (tokens.length === 1 && tokens[0]?.kind === 'plain') return tokens[0].text || ' '
    return tokens.map((token, index) => (
      <span
        key={`${row.id}-token-${index}`}
        className={token.kind === 'plain' ? undefined : `kait-unified-diff-token--${token.kind}`}
        style={buildSyntaxTokenStyle(token.kind, mergedAppearanceVars)}
      >
        {token.text}
      </span>
    ))
  }, [mergedAppearanceVars, resolvedLanguage, shouldRenderSyntaxTokens])

  const renderRow = useCallback((row: DiffDisplayRow) => {
    const tone = DIFF_ROW_TONE_CLASSNAMES[row.tone]
    const appearance = appearanceByTone[row.tone]
    return (
      <div
        key={row.id}
        className={clsx(
          'kait-unified-diff-row min-w-max grid items-start gap-x-2 px-3 py-0.5 text-[11px] leading-6 tracking-[-0.01em]',
          `kait-unified-diff-row--${row.tone}`,
          tone.row,
          rowClassName
        )}
        style={appearance.row}
      >
        <span className={clsx('kait-unified-diff-row__marker text-[11px] font-semibold', tone.marker)} style={appearance.marker}>{row.marker}</span>
        <span
          className={clsx(
            'kait-unified-diff-row__line-number text-right tabular-nums',
            row.oldNumber !== null && 'kait-unified-diff-row__line-number--active',
            tone.oldNumber
          )}
          style={appearance.oldNumber}
        >
          {row.oldNumber ?? ''}
        </span>
        <span
          className={clsx(
            'kait-unified-diff-row__line-number text-right tabular-nums',
            row.newNumber !== null && 'kait-unified-diff-row__line-number--active',
            tone.newNumber
          )}
          style={appearance.newNumber}
        >
          {row.newNumber ?? ''}
        </span>
        <span className={clsx('kait-unified-diff-row__content whitespace-pre', tone.content)} style={appearance.content} title={row.tone === 'meta' ? row.content : undefined}>{renderCodeContent(row)}</span>
      </div>
    )
  }, [appearanceByTone, renderCodeContent, rowClassName])

  return (
    <div
      ref={scrollContainerRef}
      className={clsx('kait-unified-diff-table overflow-auto', className)}
      style={mergedAppearanceVars as CSSProperties}
    >
      {virtualized && hiddenRowCount === 0 && visibleRows.length >= virtualizeThreshold ? (
        <VirtualizedList
          items={visibleRows}
          itemHeight={virtualRowHeight}
          overscan={virtualOverscan}
          threshold={virtualizeThreshold}
          scrollContainerRef={scrollContainerRef}
          renderItem={renderRow}
        />
      ) : (
        visibleRows.map((row) => renderRow(row))
      )}
      {hiddenRowCount > 0 ? (
        <div className="kait-unified-diff-table__hidden-count flex flex-wrap items-center gap-2 border-t border-ide-border/60 px-2 py-1.5 text-[11px] text-ide-muted">
          <span>
            Showing first {visibleRows.length.toLocaleString()} of {effectiveRows.length.toLocaleString()} diff rows.
          </span>
          {onShowFullDiff ? (
            <button
              type="button"
              onClick={onShowFullDiff}
              className="inline-flex items-center rounded border border-ide-border/70 px-2 py-0.5 text-[11px] font-medium text-ide-text transition-colors hover:border-ide-accent/40"
            >
              {showFullDiffLabel}
            </button>
          ) : (
            <span>Open the file view for the complete diff.</span>
          )}
        </div>
      ) : null}
    </div>
  )
}

export default UnifiedDiffTable
