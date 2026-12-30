export type DiffRowTone = 'meta' | 'hunk' | 'context' | 'add' | 'remove'

export interface DiffDisplayRow {
  id: string
  tone: DiffRowTone
  marker: string
  oldNumber: number | null
  newNumber: number | null
  content: string
}

function parseHunkHeader(line: string): { oldStart: number; newStart: number } | null {
  const match = /^@@\s+-(\d+)(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@/.exec(line)
  if (!match) return null
  return {
    oldStart: Number(match[1]),
    newStart: Number(match[2]),
  }
}

function normalizeRowContent(line: string, tone: DiffRowTone): string {
  if (tone === 'add' || tone === 'remove') return line.slice(1)
  if (tone === 'context' && line.startsWith(' ')) return line.slice(1)
  return line
}

export function buildUnifiedDiffRows(diff: string): DiffDisplayRow[] {
  const rows: DiffDisplayRow[] = []
  let oldLine = 0
  let newLine = 0
  let hasSeenHunk = false

  diff.split('\n').forEach((line, index) => {
    if (line.startsWith('@@')) {
      const header = parseHunkHeader(line)
      if (header) {
        oldLine = header.oldStart
        newLine = header.newStart
        hasSeenHunk = true
      }

      rows.push({
        id: `row-${index}`,
        tone: 'hunk',
        marker: '@@',
        oldNumber: null,
        newNumber: null,
        content: line,
      })
      return
    }

    if (line.startsWith('diff --git') || line.startsWith('index ') || line.startsWith('---') || line.startsWith('+++')) {
      rows.push({
        id: `row-${index}`,
        tone: 'meta',
        marker: '⋯',
        oldNumber: null,
        newNumber: null,
        content: line,
      })
      return
    }

    if (line.startsWith('+') && !line.startsWith('+++')) {
      rows.push({
        id: `row-${index}`,
        tone: 'add',
        marker: '+',
        oldNumber: null,
        newNumber: hasSeenHunk ? newLine : null,
        content: normalizeRowContent(line, 'add'),
      })
      if (hasSeenHunk) newLine += 1
      return
    }

    if (line.startsWith('-') && !line.startsWith('---')) {
      rows.push({
        id: `row-${index}`,
        tone: 'remove',
        marker: '-',
        oldNumber: hasSeenHunk ? oldLine : null,
        newNumber: null,
        content: normalizeRowContent(line, 'remove'),
      })
      if (hasSeenHunk) oldLine += 1
      return
    }

    const tone: DiffRowTone = hasSeenHunk ? 'context' : 'meta'
    rows.push({
      id: `row-${index}`,
      tone,
      marker: tone === 'context' ? '·' : '⋯',
      oldNumber: tone === 'context' ? oldLine : null,
      newNumber: tone === 'context' ? newLine : null,
      content: normalizeRowContent(line, tone),
    })

    if (tone === 'context') {
      oldLine += 1
      newLine += 1
    }
  })

  return rows
}
