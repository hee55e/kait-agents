export type AIInstanceEditorLayoutMode = 'default' | 'compact'

export const AI_INSTANCE_EDITOR_COMPACT_LAYOUT_MAX_WIDTH = 760

const normalizePositiveNumber = (value: number | null | undefined): number | null => {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) {
    return null
  }
  return value
}

export const resolveAIInstanceEditorLayoutMode = (
  viewportWidth: number | null | undefined,
  shellWidth: number | null | undefined,
): AIInstanceEditorLayoutMode => {
  const normalizedViewportWidth = normalizePositiveNumber(viewportWidth)
  const normalizedShellWidth = normalizePositiveNumber(shellWidth)

  const effectiveWidth = Math.min(
    normalizedViewportWidth ?? Number.POSITIVE_INFINITY,
    normalizedShellWidth ?? Number.POSITIVE_INFINITY,
  )

  if (!Number.isFinite(effectiveWidth)) {
    return 'default'
  }

  return effectiveWidth <= AI_INSTANCE_EDITOR_COMPACT_LAYOUT_MAX_WIDTH ? 'compact' : 'default'
}
