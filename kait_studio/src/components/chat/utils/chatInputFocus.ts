export const CHAT_INPUT_FOCUS_EVENT = 'kait:chat-input-focus'

export interface ChatInputFocusDetail {
  source?: string
}

export function requestChatInputFocus(
  detail: ChatInputFocusDetail = {},
  attempts = 6,
  delayMs = 60
): void {
  if (typeof window === 'undefined') return

  let remaining = Math.max(1, attempts)
  const emit = () => {
    window.dispatchEvent(new CustomEvent(CHAT_INPUT_FOCUS_EVENT, { detail }))
    remaining -= 1
    if (remaining > 0) {
      window.setTimeout(emit, delayMs)
    }
  }

  emit()
}
