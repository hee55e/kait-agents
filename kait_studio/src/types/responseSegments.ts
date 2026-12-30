/**
 * Canonical response segment contract for Studio.
 *
 * Backend canonical keys:
 * - content
 * - tool
 * - tool_output
 *
 * Legacy aliases are retained for read/write compatibility:
 * - persist -> content
 * - tool_calls -> tool
 */
export interface ResponseSegments {
  thinking?: boolean
  content?: boolean
  tool?: boolean
  tool_calls?: boolean
  tool_output?: boolean
  api_response?: boolean
  script_result?: boolean
  image_generation?: boolean
  audio_generation?: boolean
  video_generation?: boolean
  /** @deprecated compatibility alias. Use `content` as the canonical DB persistence gate. */
  persist?: boolean
  stream?: boolean
  [key: string]: boolean | undefined
}

export function normalizeResponseSegments(
  segments: ResponseSegments | null | undefined
): ResponseSegments {
  if (!segments || typeof segments !== 'object') return {}

  const normalized: ResponseSegments = { ...segments }

  // Legacy migration: persist -> content (single gate)
  if (normalized.content === undefined && normalized.persist !== undefined) {
    normalized.content = normalized.persist
  }

  // Canonical migration: tool_calls -> tool
  if (normalized.tool === undefined && normalized.tool_calls !== undefined) {
    normalized.tool = normalized.tool_calls
  }

  delete normalized.tool_calls
  delete normalized.persist
  return normalized
}
