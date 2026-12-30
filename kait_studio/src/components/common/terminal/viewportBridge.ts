import type { RuntimeOrphanTerminalInfo, TerminalInfo } from '../../../hooks/useTerminalManager'

interface ViewportBridgeDeps {
  viewportInstances: Array<{ id: string; type: string; state?: Record<string, unknown>; sessionId?: string | null }>
  createViewportInstance: (type: string, initialState?: Record<string, unknown>, title?: string | null) => string | null
  updateViewportSession: (instanceId: string, sessionId: string | null) => void
  updateViewportState: (instanceId: string, state: Record<string, unknown>) => void
  activateViewport: (instanceId: string) => void
  ensureViewportPanelOpen?: () => void
}

interface CommandRunnerViewportInfo {
  commandId: string
  command?: string | null
  status?: string | null
  exitCode?: number | null
  error?: string | null
  toolName?: string | null
}

export function openOrFocusTerminalViewport(terminal: TerminalInfo, deps: ViewportBridgeDeps): string | null {
  void terminal
  void deps
  // Legacy quarantine: public Studio no longer opens Terminal as a viewport tab.
  // Backend PTY/runtime state is intentionally untouched.
  return null
}

export function openOrFocusRuntimeTerminalViewport(
  terminal: RuntimeOrphanTerminalInfo,
  deps: ViewportBridgeDeps
): string | null {
  void terminal
  void deps
  // Legacy quarantine: detached runtime terminals are no longer attached through public viewport tabs.
  return null
}

export function openOrFocusCommandRunnerViewport(
  info: CommandRunnerViewportInfo,
  deps: ViewportBridgeDeps
): string | null {
  if (!info.commandId.trim()) return null
  void deps
  // Legacy quarantine: command-runner output stays in its native tool/chat surface until
  // the future IntegratedTerminalPanel replaces terminal viewport tabs.
  return null
}

export function openOrFocusTerminalManagerViewport(
  deps: Omit<ViewportBridgeDeps, 'updateViewportSession' | 'updateViewportState'>
): string | null {
  void deps
  // Legacy quarantine: Terminal Manager is hidden from the public viewport surface.
  return null
}
