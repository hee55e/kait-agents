import clsx from 'clsx'
import { Check, Copy, Download } from 'lucide-react'
import { memo, useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { MARKDOWN_CLASS_HOOKS } from '../markdownClassHooks'

export interface MarkdownTableBlockProps {
  headers: ReactNode[]
  alignments: Array<'left' | 'center' | 'right'>
  rows: ReactNode[][]
  exportFileName?: string
}

// Table surface: typography and tone live here; geometry (padding, rules, alignment)
// stays owned by markdownThemeContract.css so the two never fight. A table is a
// relational grid, not a nested card — horizontal rules encode rows, and the
// surrounding chat column already owns the perimeter.
export const MARKDOWN_TABLE_CONTAINER_CLASS = 'group/table relative my-4'
export const MARKDOWN_TABLE_SCROLL_CLASS = 'markdown-table-scroll max-w-full overflow-x-auto overscroll-x-contain'
export const MARKDOWN_TABLE_CLASS = 'w-full border-separate border-spacing-0 text-sm'
export const MARKDOWN_TABLE_HEAD_CLASS = ''
export const MARKDOWN_TABLE_BODY_CLASS = ''
export const MARKDOWN_TABLE_ROW_CLASS = 'transition-colors'
export const MARKDOWN_TABLE_HEADER_CLASS = 'text-[0.8rem] font-semibold text-ide-text'
export const MARKDOWN_TABLE_CELL_CLASS = 'leading-relaxed text-ide-text'

function normalizeTableCellText(value: string): string {
  return value
    .replace(/\u00a0/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function escapeCsvCell(value: string): string {
  if (!/[",\r\n]/.test(value)) return value
  return `"${value.replace(/"/g, '""')}"`
}

export function getMarkdownTableAlignClass(align: string | null | undefined): string {
  if (align === 'center') return 'text-center'
  if (align === 'right') return 'text-right'
  return 'text-left'
}

export function extractMarkdownTableMatrix(table: HTMLTableElement | null): string[][] {
  if (!table) return []
  return Array.from(table.rows)
    .map((row) => Array.from(row.cells).map((cell) => normalizeTableCellText(cell.textContent || '')))
    .filter((row) => row.some((cell) => cell.length > 0))
}

export function serializeMarkdownTableTsv(matrix: string[][]): string {
  return matrix.map((row) => row.join('\t')).join('\n')
}

export function serializeMarkdownTableCsv(matrix: string[][]): string {
  return matrix
    .map((row) => row.map((cell) => escapeCsvCell(cell)).join(','))
    .join('\r\n')
}

interface MarkdownTableFrameProps {
  children: ReactNode
  exportFileName?: string
}

export const MarkdownTableFrame = memo(function MarkdownTableFrame({
  children,
  exportFileName = 'markdown-table.csv',
}: MarkdownTableFrameProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const copyResetTimerRef = useRef<number | null>(null)
  const [copied, setCopied] = useState(false)

  useEffect(() => () => {
    if (copyResetTimerRef.current !== null) {
      window.clearTimeout(copyResetTimerRef.current)
    }
  }, [])

  const readMatrix = useCallback(() => {
    const table = containerRef.current?.querySelector('table') || null
    return extractMarkdownTableMatrix(table)
  }, [])

  const handleCopy = useCallback(async () => {
    const matrix = readMatrix()
    if (matrix.length === 0 || !navigator.clipboard?.writeText) return
    try {
      await navigator.clipboard.writeText(serializeMarkdownTableTsv(matrix))
      setCopied(true)
      if (copyResetTimerRef.current !== null) {
        window.clearTimeout(copyResetTimerRef.current)
      }
      copyResetTimerRef.current = window.setTimeout(() => {
        setCopied(false)
        copyResetTimerRef.current = null
      }, 1800)
    } catch (error) {
      console.error('[MarkdownTableFrame] Failed to copy table:', error)
    }
  }, [readMatrix])

  const handleSave = useCallback(() => {
    const matrix = readMatrix()
    if (matrix.length === 0 || typeof document === 'undefined') return

    const csv = serializeMarkdownTableCsv(matrix)
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
    const objectUrl = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = objectUrl
    link.download = exportFileName
    link.rel = 'noopener'
    link.style.display = 'none'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(objectUrl)
  }, [exportFileName, readMatrix])

  return (
    <div ref={containerRef} className={clsx(MARKDOWN_CLASS_HOOKS.tableContainer, MARKDOWN_TABLE_CONTAINER_CLASS)}>
      <div className="pointer-events-none absolute inset-y-0 left-0 z-[1] w-4 bg-gradient-to-r to-transparent" />
      <div className="pointer-events-none absolute inset-y-0 right-0 z-[1] w-4 bg-gradient-to-l to-transparent" />
      <div className="markdown-table-mobile-affordance hidden" aria-hidden="true">Swipe</div>
      <div className="absolute right-2 top-2 z-[3] invisible opacity-0 transition duration-150 group-hover/table:visible group-hover/table:opacity-100 group-focus-within/table:visible group-focus-within/table:opacity-100">
        <div className="flex items-center gap-1 rounded-xl border border-ide-border/70 p-1 backdrop-blur-md">
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
            title={copied ? 'Table copied' : 'Copy table'}
            aria-label={copied ? 'Table copied' : 'Copy table'}
          >
            {copied ? <Check size={14} className="text-ide-success" /> : <Copy size={14} />}
          </button>
          <button
            type="button"
            onClick={handleSave}
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
            title="Save table as CSV"
            aria-label="Save table as CSV"
          >
            <Download size={14} />
          </button>
        </div>
      </div>
      <div
        className={MARKDOWN_TABLE_SCROLL_CLASS}
        role="region"
        aria-label="Scrollable table"
        tabIndex={0}
      >
        {children}
      </div>
    </div>
  )
})

export const MarkdownTableBlock = memo(function MarkdownTableBlock({
  headers,
  alignments,
  rows,
  exportFileName,
}: MarkdownTableBlockProps) {
  return (
    <MarkdownTableFrame exportFileName={exportFileName}>
      <table className={clsx(MARKDOWN_CLASS_HOOKS.table, MARKDOWN_TABLE_CLASS)}>
        <thead className={clsx(MARKDOWN_CLASS_HOOKS.tableHead, MARKDOWN_TABLE_HEAD_CLASS)}>
          <tr className={clsx(MARKDOWN_CLASS_HOOKS.tableRow, MARKDOWN_TABLE_ROW_CLASS)}>
            {headers.map((header, idx) => (
              <th
                key={`th-${idx}`}
                className={clsx(
                  MARKDOWN_CLASS_HOOKS.tableHeader,
                  MARKDOWN_TABLE_HEADER_CLASS,
                  getMarkdownTableAlignClass(alignments[idx])
                )}
              >
                {header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className={clsx(MARKDOWN_CLASS_HOOKS.tableBody, MARKDOWN_TABLE_BODY_CLASS)}>
          {rows.map((row, rowIdx) => (
            <tr
              key={`tr-${rowIdx}`}
              className={clsx(
                MARKDOWN_CLASS_HOOKS.tableRow,
                MARKDOWN_TABLE_ROW_CLASS
              )}
            >
              {row.map((cell, cellIdx) => (
                <td
                  key={`td-${rowIdx}-${cellIdx}`}
                  className={clsx(
                    MARKDOWN_CLASS_HOOKS.tableCell,
                    MARKDOWN_TABLE_CELL_CLASS,
                    getMarkdownTableAlignClass(alignments[cellIdx])
                  )}
                >
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </MarkdownTableFrame>
  )
})
