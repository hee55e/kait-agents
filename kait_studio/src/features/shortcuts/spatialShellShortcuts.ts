import { useCallback } from 'react'
import { useKeyboardShortcut } from '../../hooks/useKeyboardShortcut'
import { STUDIO_SHORTCUTS } from './registry'

const SHELL_SPATIAL_ARROW_OWNER_SELECTOR = [
  'input',
  'textarea',
  'select',
  '[contenteditable="true"]',
  '[contenteditable=""]',
  '[role="textbox"]',
  '[role="combobox"]',
  '[role="listbox"]',
  '[role="tree"]',
  '[role="grid"]',
  '[role="menu"]',
  '[role="menubar"]',
  '[role="radiogroup"]',
  '[aria-modal="true"]',
  '[data-shell-spatial-shortcuts="ignore"]',
  '[data-kait-shell-spatial-shortcuts="ignore"]',
  '.monaco-editor',
  '.xterm',
  '.react-flow',
].join(',')

export interface UseSpatialShellShortcutsOptions {
  enabled?: boolean
  onToggleActivityBar: () => void
  onToggleLeftExplorer: () => void
  onToggleRightPanel: () => void
  onToggleTopChrome: () => void
}

const hasModifierKey = (event: KeyboardEvent): boolean => (
  event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
)

const closestElement = (target: EventTarget | null): Element | null => (
  target instanceof Element ? target : null
)

const isInsideArrowOwningSurface = (element: Element | null): boolean => {
  if (!element) return false
  return Boolean(element.closest(SHELL_SPATIAL_ARROW_OWNER_SELECTOR))
}

export function isShellSpatialShortcutEventAllowed(event: KeyboardEvent): boolean {
  if (hasModifierKey(event)) return false
  if (event.isComposing) return false
  if (event.defaultPrevented) return false

  if (typeof document === 'undefined') return true

  if (document.body?.getAttribute('data-modal-open') === 'true') return false

  const targetElement = closestElement(event.target)
  if (isInsideArrowOwningSurface(targetElement)) return false

  const activeElement = document.activeElement instanceof Element ? document.activeElement : null
  if (isInsideArrowOwningSurface(activeElement)) return false

  return true
}

export function isShellActivityBarShortcutEventAllowed(event: KeyboardEvent): boolean {
  if (!event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return false
  if (event.isComposing) return false
  if (event.defaultPrevented) return false

  if (typeof document === 'undefined') return true
  if (document.body?.getAttribute('data-modal-open') === 'true') return false

  const targetElement = closestElement(event.target)
  if (isInsideArrowOwningSurface(targetElement)) return false

  const activeElement = document.activeElement instanceof Element ? document.activeElement : null
  if (isInsideArrowOwningSurface(activeElement)) return false

  return true
}

export function useSpatialShellShortcuts({
  enabled = true,
  onToggleActivityBar,
  onToggleLeftExplorer,
  onToggleRightPanel,
  onToggleTopChrome,
}: UseSpatialShellShortcutsOptions): void {
  const runIfShellOwnsArrow = useCallback((event: KeyboardEvent, action: () => void) => {
    if (!isShellSpatialShortcutEventAllowed(event)) return

    event.preventDefault()
    event.stopPropagation()
    action()
  }, [])

  const runIfShellOwnsActivityBarShortcut = useCallback((event: KeyboardEvent) => {
    if (!isShellActivityBarShortcutEventAllowed(event)) return

    event.preventDefault()
    event.stopPropagation()
    onToggleActivityBar()
  }, [onToggleActivityBar])

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.TOGGLE_ACTIVITY_BAR,
    onTrigger: runIfShellOwnsActivityBarShortcut,
    enabled,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: false,
    stopPropagation: false,
    capture: true,
  })

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.TOGGLE_LEFT_EXPLORER,
    onTrigger: (event) => runIfShellOwnsArrow(event, onToggleLeftExplorer),
    enabled,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: false,
    stopPropagation: false,
    capture: true,
  })

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.TOGGLE_RIGHT_PANEL,
    onTrigger: (event) => runIfShellOwnsArrow(event, onToggleRightPanel),
    enabled,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: false,
    stopPropagation: false,
    capture: true,
  })

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.TOGGLE_TOP_CHROME,
    onTrigger: (event) => runIfShellOwnsArrow(event, onToggleTopChrome),
    enabled,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: false,
    stopPropagation: false,
    capture: true,
  })
}
