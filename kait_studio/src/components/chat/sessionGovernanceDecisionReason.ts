import type { GovernanceDecisionRecord } from '../../api/governance.contract'

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function clipText(value: string, maxChars = 280): string {
  const text = value.trim()
  if (text.length <= maxChars) return text
  return `${text.slice(0, maxChars - 3).trimEnd()}...`
}

function extractBalancedJsonObject(text: string): string | null {
  const source = text.trim()
  const start = source.indexOf('{')
  if (start < 0) return null

  let depth = 0
  let inString = false
  let escape = false

  for (let index = start; index < source.length; index += 1) {
    const char = source[index]
    if (inString) {
      if (escape) {
        escape = false
      } else if (char === '\\') {
        escape = true
      } else if (char === '"') {
        inString = false
      }
      continue
    }

    if (char === '"') {
      inString = true
      continue
    }
    if (char === '{') depth += 1
    if (char === '}') {
      depth -= 1
      if (depth === 0) {
        return source.slice(start, index + 1)
      }
    }
  }
  return null
}

function tryParseReasonObject(value: unknown): string {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return ''
  const reason = normalizeText((value as Record<string, unknown>).reason)
  if (reason) return reason
  const message = normalizeText((value as Record<string, unknown>).message)
  if (message) return message
  return ''
}

function tryParseReasonString(value: unknown): string {
  const text = normalizeText(value)
  if (!text) return ''

  const candidate = extractBalancedJsonObject(text)
  if (candidate) {
    try {
      const parsed = JSON.parse(candidate) as unknown
      const parsedReason = tryParseReasonObject(parsed)
      if (parsedReason) return parsedReason
    } catch {
      // ignore and fall through
    }
  }

  return ''
}

export function resolveGovernanceDecisionReason(decision: GovernanceDecisionRecord, fallbackText: string): string {
  const directReason = normalizeText(decision.reason)
  if (directReason) return directReason

  const errorInfoReason = tryParseReasonObject(decision.error_info)
  if (errorInfoReason) return errorInfoReason

  const rawOutputReason = tryParseReasonObject(decision.raw_output) || tryParseReasonString(decision.raw_output)
  if (rawOutputReason) return rawOutputReason

  const rawPreview = normalizeText(decision.raw_output)
  if (rawPreview) return clipText(rawPreview)

  return fallbackText
}
