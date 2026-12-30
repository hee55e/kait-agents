/**
 * Viewport Types
 */

export interface ViewportInstance {
  id: string
  type: string
  title: string
  pinned?: boolean
  state?: Record<string, unknown>
  sessionId?: string | null
}
