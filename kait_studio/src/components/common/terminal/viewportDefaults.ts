export function shouldPreferWindowsViewportPowerShell(platform: string | undefined = typeof navigator !== 'undefined' ? navigator.platform : ''): boolean {
  return /win/i.test(String(platform || '').trim())
}

export function applyPreferredViewportTerminalDefaults(
  state: Record<string, unknown>,
  platform: string | undefined = typeof navigator !== 'undefined' ? navigator.platform : ''
): Record<string, unknown> {
  const nextState: Record<string, unknown> = { ...state }
  const rawShell = typeof nextState.shell === 'string' ? nextState.shell.trim() : ''
  const rawShellMode = typeof nextState.shell_mode === 'string'
    ? nextState.shell_mode.trim().toLowerCase()
    : typeof nextState.shellMode === 'string'
      ? nextState.shellMode.trim().toLowerCase()
      : ''

  const hasExplicitShell = rawShell.length > 0 && !['auto', 'default', 'shell'].includes(rawShell.toLowerCase())
  const hasExplicitShellMode = rawShellMode.length > 0 && rawShellMode !== 'auto'

  if (!shouldPreferWindowsViewportPowerShell(platform) || hasExplicitShell || hasExplicitShellMode) {
    return nextState
  }

  nextState.shell_mode = 'powershell'
  return nextState
}
