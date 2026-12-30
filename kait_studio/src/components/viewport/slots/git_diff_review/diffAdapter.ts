import { buildUnifiedDiffRows, type DiffDisplayRow } from '../../../../utils/diff'
import type { GitFileDiffResponse } from './types'

export interface SplitDiffDisplayPair {
  id: string
  left: DiffDisplayRow | null
  right: DiffDisplayRow | null
  tone: DiffDisplayRow['tone'] | 'change'
}

export function buildUnifiedDiffRowsFromGitResponse(diff: GitFileDiffResponse | null): DiffDisplayRow[] | null {
  if (!diff?.unified_diff) return null
  return buildUnifiedDiffRows(diff.unified_diff)
}

function cloneForSplit(row: DiffDisplayRow, side: 'left' | 'right'): DiffDisplayRow {
  if (row.tone === 'remove') {
    return side === 'left'
      ? row
      : { ...row, marker: '', oldNumber: null, newNumber: null, content: '' }
  }
  if (row.tone === 'add') {
    return side === 'right'
      ? row
      : { ...row, marker: '', oldNumber: null, newNumber: null, content: '' }
  }
  if (row.tone === 'context') {
    return {
      ...row,
      marker: '·',
      oldNumber: side === 'left' ? row.oldNumber : null,
      newNumber: side === 'right' ? row.newNumber : null,
    }
  }
  return row
}

export function buildSplitDiffPairs(rows: DiffDisplayRow[] | null): SplitDiffDisplayPair[] {
  if (!rows) return []
  const pairs: SplitDiffDisplayPair[] = []
  let pendingRemovals: DiffDisplayRow[] = []
  let pendingAdds: DiffDisplayRow[] = []

  const flushPending = () => {
    const count = Math.max(pendingRemovals.length, pendingAdds.length)
    for (let index = 0; index < count; index += 1) {
      const removeRow = pendingRemovals[index] || null
      const addRow = pendingAdds[index] || null
      pairs.push({
        id: `change-${removeRow?.id || 'empty'}-${addRow?.id || 'empty'}-${pairs.length}`,
        left: removeRow ? cloneForSplit(removeRow, 'left') : null,
        right: addRow ? cloneForSplit(addRow, 'right') : null,
        tone: 'change',
      })
    }
    pendingRemovals = []
    pendingAdds = []
  }

  rows.forEach((row) => {
    if (row.tone === 'remove') {
      pendingRemovals.push(row)
      return
    }
    if (row.tone === 'add') {
      pendingAdds.push(row)
      return
    }

    flushPending()
    pairs.push({
      id: `row-${row.id}`,
      left: cloneForSplit(row, 'left'),
      right: cloneForSplit(row, 'right'),
      tone: row.tone,
    })
  })
  flushPending()

  return pairs
}
