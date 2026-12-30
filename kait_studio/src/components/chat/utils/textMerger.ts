/**
 * Merge streaming text chunks with overlap detection
 * Updated: 2026-02-06 (Fix: Conservative overlap handling for non-delta chunks)
 *
 * Handles cases where streaming tokens may overlap with existing content,
 * ensuring smooth concatenation without duplication.
 */

/**
 * Merge streaming text with existing content
 *
 * @param existing - The existing text content
 * @param incoming - The incoming text chunk
 * @param maxOverlap - Maximum characters to check for overlap (default: 200)
 * @returns Merged text without duplicates
 */
function normalizeComparableText(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

function isRepeatedSnapshotEcho(
  existing: string,
  incoming: string,
  minOverlap: number
): boolean {
  if (existing.length < minOverlap || incoming.length <= existing.length) return false
  if (!incoming.startsWith(existing)) return false

  const normalizedExisting = normalizeComparableText(existing)
  const normalizedSuffix = normalizeComparableText(incoming.slice(existing.length))

  if (!normalizedExisting || !normalizedSuffix) return false
  return normalizedSuffix === normalizedExisting
}

function isPrefixedSnapshotEcho(
  existing: string,
  incoming: string,
  minOverlap: number
): boolean {
  if (existing.length < minOverlap || incoming.length <= existing.length) return false

  const normalizedExisting = normalizeComparableText(existing)
  const normalizedIncoming = normalizeComparableText(incoming)

  if (!normalizedExisting || !normalizedIncoming) return false
  return (
    normalizedIncoming.endsWith(normalizedExisting) &&
    !normalizedIncoming.startsWith(normalizedExisting)
  )
}

export function mergeStreamingText(
  existing: string | undefined | null,
  incoming: string | undefined | null,
  maxOverlap: number = 200
): string {
  if (!incoming) return existing || ''
  if (!existing) return incoming

  // NOTE:
  // Backend SHOULD send pure deltas, but some providers (or fallback paths)
  // occasionally emit snapshot-like chunks that repeat prior content.
  // We keep dedupe conservative to avoid breaking Korean incremental tokens.

  if (existing === incoming) return existing

  const minOverlap = 16
  const existingLen = existing.length
  const incomingLen = incoming.length
  const max = Math.min(existingLen, incomingLen, maxOverlap)

  if (incomingLen >= minOverlap && existing.endsWith(incoming)) return existing

  if (isPrefixedSnapshotEcho(existing, incoming, minOverlap)) return existing

  // Snapshot-style chunks can be very short when providers resend the full
  // text-so-far (especially around interrupted/stop flows), so prefix replacement
  // must not require a long overlap threshold.
  if (incoming.startsWith(existing)) {
    if (isRepeatedSnapshotEcho(existing, incoming, minOverlap)) return existing
    return incoming
  }

  if (max >= minOverlap) {
    for (let size = max; size >= minOverlap; size -= 1) {
      if (existing.slice(existingLen - size) === incoming.slice(0, size)) {
        return existing + incoming.slice(size)
      }
    }
  }

  return existing + incoming
}
