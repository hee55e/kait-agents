const THINKING_TEXT_DEPTH_LIMIT = 4
const THINKING_TEXT_ENTRY_LIMIT = 8

const THINKING_TEXT_KEYS = [
  'text',
  'thinking',
  'content',
  'message',
  'summary',
  'details',
  'answer',
  'output',
  'result',
  'data',
] as const

function hasMeaningfulText(value: string): boolean {
  return value.trim().length > 0
}

export function extractThinkingText(value: unknown, depth = 0): string {
  if (depth > THINKING_TEXT_DEPTH_LIMIT || value == null) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)

  if (Array.isArray(value)) {
    const collected: string[] = []
    value.slice(0, THINKING_TEXT_ENTRY_LIMIT).forEach((entry) => {
      const extracted = extractThinkingText(entry, depth + 1)
      if (!hasMeaningfulText(extracted) || collected.includes(extracted)) return
      collected.push(extracted)
    })
    return collected.join('\n').trim()
  }

  if (typeof value !== 'object') return ''

  const record = value as Record<string, unknown>
  for (const key of THINKING_TEXT_KEYS) {
    if (!(key in record)) continue
    const extracted = extractThinkingText(record[key], depth + 1)
    if (hasMeaningfulText(extracted)) return extracted
  }

  const nestedValues = Object.values(record)
  const collected: string[] = []
  nestedValues.slice(0, THINKING_TEXT_ENTRY_LIMIT).forEach((entry) => {
    const extracted = extractThinkingText(entry, depth + 1)
    if (!hasMeaningfulText(extracted) || collected.includes(extracted)) return
    collected.push(extracted)
  })
  if (collected.length > 0) {
    return collected.join('\n').trim()
  }

  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return ''
  }
}

export function pickFirstThinkingText(...candidates: unknown[]): string {
  for (const candidate of candidates) {
    const extracted = extractThinkingText(candidate)
    if (hasMeaningfulText(extracted)) return extracted
  }
  return ''
}
