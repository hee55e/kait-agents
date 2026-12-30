import { createContext } from 'react'

// Only the assistant's response text renderer supplies this identity. An arbitrary
// Markdown fence (including one composed by the human) isn't a protected offer.
export const ResponseLoginMediaContext = createContext<{ sessionId: string; executionId: string; turnId?: string } | null>(null)

export function readResponseLoginOrigin(text: string): string | undefined {
  if (text.length > 514 || text.trim().includes('\n')) return undefined
  try {
    const value = JSON.parse(text) as Record<string, unknown> | null
    if (!value || Object.keys(value).length !== 1 || typeof value.origin !== 'string' ||
        !/^https:\/\/[a-z0-9.-]+(?::[1-9][0-9]{0,4})?$/.test(value.origin)) return undefined
    const url = new URL(value.origin)
    return url.origin === value.origin ? value.origin : undefined
  } catch { return undefined }
}
