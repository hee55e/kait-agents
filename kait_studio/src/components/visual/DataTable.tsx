import { useState, useMemo, type ReactNode } from 'react'
import { ChevronDown, ChevronUp, ChevronLeft, ChevronRight } from 'lucide-react'

/**
 * DataTable Types
 */
interface DataTableData {
  headers?: string[]
  rows?: (string | number | ReactNode)[][]
  caption?: string
  sortable?: boolean
  paginated?: boolean
  pageSize?: number
}

interface DataTableProps {
  data: DataTableData | null
  title?: string
}

interface SortConfig {
  key: string | null
  direction: 'asc' | 'desc'
}

interface SortIndicatorProps {
  header: string
  sortConfig: SortConfig
}

/**
 * UVIP DataTable Component
 *
 * Structured Output의 data_table 컴포넌트를 렌더링
 *
 * Expected data format:
 * {
 *   headers: ["Column1", "Column2", ...],
 *   rows: [
 *     ["value1", "value2", ...],
 *     ["value3", "value4", ...],
 *   ],
 *   // Optional:
 *   caption: "Table description",
 *   sortable: true,
 *   paginated: true,
 *   pageSize: 10
 * }
 */
export default function DataTable({ data, title }: DataTableProps) {
  const [sortConfig, setSortConfig] = useState<SortConfig>({ key: null, direction: 'asc' })
  const [currentPage, setCurrentPage] = useState(0)

  // Destructure with defaults
  const {
    headers = [],
    rows = [],
    caption,
    sortable = true,
    paginated = false,
    pageSize = 10
  } = data || {}

  // Sort rows
  const sortedRows = useMemo(() => {
    if (!sortConfig.key || !sortable) return rows

    const columnIndex = headers.indexOf(sortConfig.key)
    if (columnIndex === -1) return rows

    return [...rows].sort((a, b) => {
      const aVal = a[columnIndex]
      const bVal = b[columnIndex]

      // Handle numbers
      const aNum = parseFloat(String(aVal))
      const bNum = parseFloat(String(bVal))

      if (!isNaN(aNum) && !isNaN(bNum)) {
        return sortConfig.direction === 'asc' ? aNum - bNum : bNum - aNum
      }

      // Handle strings
      const aStr = String(aVal || '').toLowerCase()
      const bStr = String(bVal || '').toLowerCase()

      if (sortConfig.direction === 'asc') {
        return aStr.localeCompare(bStr)
      }
      return bStr.localeCompare(aStr)
    })
  }, [rows, sortConfig, headers, sortable])

  // Paginate rows
  const paginatedRows = useMemo(() => {
    if (!paginated) return sortedRows

    const start = currentPage * pageSize
    return sortedRows.slice(start, start + pageSize)
  }, [sortedRows, currentPage, pageSize, paginated])

  const totalPages = Math.ceil(rows.length / pageSize)

  // Handle sort click
  const handleSort = (header: string) => {
    if (!sortable) return

    setSortConfig(prev => ({
      key: header,
      direction: prev.key === header && prev.direction === 'asc' ? 'desc' : 'asc'
    }))
  }

  // Render sort indicator
  const SortIndicator = ({ header, sortConfig }: SortIndicatorProps) => {
    if (sortConfig.key !== header) {
      return <ChevronDown size={14} className="opacity-30" />
    }
    return sortConfig.direction === 'asc'
      ? <ChevronUp size={14} className="text-ide-accent" />
      : <ChevronDown size={14} className="text-ide-accent" />
  }

  if (!headers.length || !rows.length) {
    return (
      <div className="p-4 text-ide-muted text-sm">
        No data available
      </div>
    )
  }

  return (
    <div className="my-2 rounded-lg border border-ide-border overflow-hidden">
      {/* Title */}
      {title && (
        <div className="px-4 py-2 bg-ide-sidebar border-b border-ide-border">
          <h4 className="text-sm font-medium text-ide-text">{title}</h4>
        </div>
      )}

      {/* Table Container */}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          {/* Caption */}
          {caption && (
            <caption className="px-4 py-2 text-xs text-ide-muted text-left bg-ide-bg">
              {caption}
            </caption>
          )}

          {/* Header */}
          <thead>
            <tr className="bg-ide-sidebar border-b border-ide-border">
              {headers.map((header, idx) => (
                <th
                  key={idx}
                  onClick={() => handleSort(header)}
                  className={`px-4 py-2 text-left font-medium text-ide-text ${
                    sortable ? 'cursor-pointer hover:bg-ide-bg select-none' : ''
                  }`}
                >
                  <div className="flex items-center gap-1">
                    <span>{header}</span>
                    {sortable && <SortIndicator header={header} sortConfig={sortConfig} />}
                  </div>
                </th>
              ))}
            </tr>
          </thead>

          {/* Body */}
          <tbody>
            {paginatedRows.map((row, rowIdx) => (
              <tr
                key={rowIdx}
                className="border-b border-ide-border last:border-b-0"
              >
                {row.map((cell, cellIdx) => (
                  <td key={cellIdx} className="px-4 py-2 text-ide-text">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Pagination */}
      {paginated && totalPages > 1 && (
        <div className="px-4 py-2 bg-ide-sidebar border-t border-ide-border flex items-center justify-between">
          <span className="text-xs text-ide-muted">
            Page {currentPage + 1} of {totalPages} ({rows.length} rows)
          </span>
          <div className="flex items-center gap-1">
            <button
              onClick={() => setCurrentPage(p => Math.max(0, p - 1))}
              disabled={currentPage === 0}
              className="p-1 rounded hover:bg-ide-bg disabled:opacity-30 disabled:cursor-not-allowed"
            >
              <ChevronLeft size={16} />
            </button>
            <button
              onClick={() => setCurrentPage(p => Math.min(totalPages - 1, p + 1))}
              disabled={currentPage >= totalPages - 1}
              className="p-1 rounded hover:bg-ide-bg disabled:opacity-30 disabled:cursor-not-allowed"
            >
              <ChevronRight size={16} />
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
