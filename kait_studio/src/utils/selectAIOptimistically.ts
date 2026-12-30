export interface OptimisticAISelectionCandidate {
  ai_instance_id?: string | null
  cognitive_pipeline?: unknown
  [key: string]: unknown
}

interface SelectAIOptimisticallyOptions<T extends OptimisticAISelectionCandidate> {
  currentAIId?: string | null
  targetAI: T
  applyAI: (ai: T) => void
  hydrateAI: (aiInstanceId: string) => Promise<T>
  readCurrentAIId?: () => string | null | undefined
  onHydrateError?: (error: unknown) => void
}

function normalizeAIId(value: string | null | undefined): string {
  return typeof value === 'string' ? value.trim() : ''
}

export async function selectAIOptimistically<T extends OptimisticAISelectionCandidate>({
  currentAIId,
  targetAI,
  applyAI,
  hydrateAI,
  readCurrentAIId,
  onHydrateError,
}: SelectAIOptimisticallyOptions<T>): Promise<T | null> {
  const targetAIId = normalizeAIId(targetAI.ai_instance_id)
  if (!targetAIId) return null
  if (normalizeAIId(currentAIId) === targetAIId) return null

  applyAI(targetAI)

  try {
    const hydratedAI = await hydrateAI(targetAIId)
    if (readCurrentAIId && normalizeAIId(readCurrentAIId()) !== targetAIId) {
      return null
    }
    applyAI(hydratedAI)
    return hydratedAI
  } catch (error) {
    onHydrateError?.(error)
    return null
  }
}
