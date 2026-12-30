import type { StreamStateEntry } from '../runtime/useChatCoreSharedRuntime'

export type StreamTerminalStateStore = Record<string, StreamStateEntry>

export function markStreamTerminalEventReceived(
  store: StreamTerminalStateStore,
  sessionKey: string | null | undefined,
  eventType?: string | null,
): void {
  if (!sessionKey) return
  const existing = store[sessionKey]
  if (existing) {
    existing.terminalEventReceived = true
    existing.terminalEventType = eventType || null
    return
  }
  store[sessionKey] = {
    blocks: [],
    hasTokens: false,
    terminalEventReceived: true,
    terminalEventType: eventType || null,
  }
}

export function hasStreamTerminalEventReceived(
  store: StreamTerminalStateStore,
  sessionKey: string | null | undefined,
): boolean {
  if (!sessionKey) return false
  return Boolean(store[sessionKey]?.terminalEventReceived)
}
