export const CURRENT_AI_STORAGE_KEY = 'kait-current-ai-instance-id'

function normalizeAIInstanceId(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export function readPersistedCurrentAIId(): string | null {
  if (typeof window === 'undefined') {
    return null
  }

  try {
    return normalizeAIInstanceId(window.localStorage.getItem(CURRENT_AI_STORAGE_KEY)) || null
  } catch {
    return null
  }
}

export function persistCurrentAIId(aiInstanceId: string | null | undefined): void {
  if (typeof window === 'undefined') return

  const normalized = normalizeAIInstanceId(aiInstanceId)

  try {
    if (normalized) {
      window.localStorage.setItem(CURRENT_AI_STORAGE_KEY, normalized)
      return
    }

    window.localStorage.removeItem(CURRENT_AI_STORAGE_KEY)
  } catch {
    // Ignore localStorage failures in restricted environments.
  }
}

export function clearPersistedCurrentAIId(): void {
  persistCurrentAIId(null)
}
