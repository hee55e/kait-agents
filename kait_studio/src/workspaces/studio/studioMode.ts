import { isElectronHostWindow, readDesktopHostWindowRole } from '../../utils/desktopHostWindow'
import { getMiniChatContextFromUrl } from '../../services/miniChatWindowBridge'
export type StudioMode = 'default' | 'mini' | 'chat-full' | 'pixel-hire' | 'pixel-hire-legacy'

const STUDIO_MODE_QUERY_KEY = 'mode'
const DEFAULT_STUDIO_MODE: StudioMode = 'default'

// A mini-chat popup is opened via window.open (miniChatWindowBridge) on both web and desktop,
// and is identified unambiguously by its URL carrying mode=mini + mini_chat_id. On desktop the
// popup can inherit the opener's host-window role (main), which would otherwise route it to the
// full Studio shell. The mini-chat identity SSOT is the URL, so this signal must win over role.
function isMiniChatPopupWindow(): boolean {
  if (typeof window === 'undefined') return false
  const context = getMiniChatContextFromUrl()
  return context.mode === 'mini' && Boolean(context.windowId)
}

export function parseStudioMode(search?: string | null): StudioMode {
  if (!search) return DEFAULT_STUDIO_MODE

  try {
    const mode = new URLSearchParams(search).get(STUDIO_MODE_QUERY_KEY)
    switch (mode) {
      case 'mini':
      case 'chat-full':
      case 'pixel-hire':
      case 'pixel-hire-legacy':
        return mode
      default:
        return DEFAULT_STUDIO_MODE
    }
  } catch {
    return DEFAULT_STUDIO_MODE
  }
}

export function readCurrentStudioMode(): StudioMode {
  // Honor an explicit mini-chat popup URL before the desktop host role: such a popup is created
  // by miniChatWindowBridge and may inherit the opener window's 'main' role on desktop, which
  // would incorrectly route it to the full shell instead of the mini surface.
  if (isMiniChatPopupWindow()) return 'mini'

  if (typeof window !== 'undefined' && isElectronHostWindow(window)) {
    const hostRole = readDesktopHostWindowRole(window)
    if (hostRole === 'mini' || hostRole === 'miniPopup') return 'mini'
    if (hostRole === 'chatFull') return 'chat-full'
    if (hostRole === 'main') return 'default'
  }

  const search = typeof window !== 'undefined' ? window.location.search : ''
  return parseStudioMode(search)
}
