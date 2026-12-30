/**
 * Compact tool envelope: `OK <tool>` followed by `key: value` lines.
 *
 * Persisted tool results are not always JSON: the chat layer stores the
 * human-facing envelope, so a structured result such as `{status, request_id}`
 * survives only as text. Reading it here keeps every consumer independent of
 * which serialization the storage layer happened to choose, and applies to every
 * tool rather than special-casing one name.
 *
 * This is the single owner of that decoding. Callers that need a structured view
 * of a possibly-envelope result (`browserAuth`, UI app receipts) must come here
 * instead of re-parsing the text, so the shapes cannot drift apart.
 */

export function readCompactToolEnvelope(
  text: string,
  expectedTool?: string
): Record<string, unknown> | undefined {
  const lines = text.split('\n')
  const header = /^OK\s+(\S+)/.exec(lines[0]?.trim() ?? '')
  // The envelope names its own tool. Requiring it to match keeps an unrelated
  // result from anchoring a card whose fields happen to look the same.
  if (!header || lines.length < 2) return undefined
  if (expectedTool !== undefined && header[1] !== expectedTool) return undefined
  const fields: Record<string, unknown> = {}
  for (const line of lines.slice(1)) {
    const match = /^([A-Za-z_][A-Za-z0-9_]*):\s*(\S.*)$/.exec(line.trim())
    if (match) fields[match[1]] = match[2].trim()
  }
  return Object.keys(fields).length ? fields : undefined
}

/** Read a tool result as fields, whether it was persisted as JSON or as envelope text. */
export function readToolResultFields(
  result: unknown,
  expectedTool?: string
): Record<string, unknown> | undefined {
  if (Array.isArray(result)) {
    // A content-part list is another storage shape for the same result.
    const text = result
      .map(part => (part && typeof part === 'object' && typeof (part as { text?: unknown }).text === 'string'
        ? (part as { text: string }).text : ''))
      .join('')
    return text ? readToolResultFields(text, expectedTool) : undefined
  }
  if (typeof result === 'string') {
    try {
      const parsed = JSON.parse(result) as unknown
      if (parsed && typeof parsed === 'object') return parsed as Record<string, unknown>
    } catch { /* not JSON: fall through to the compact envelope */ }
    return readCompactToolEnvelope(result, expectedTool)
  }
  return result && typeof result === 'object' ? result as Record<string, unknown> : undefined
}
