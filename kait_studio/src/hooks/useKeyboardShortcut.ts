import { useEffect, useMemo, useRef, type RefObject } from 'react'

export type KeyboardShortcutInput = string | readonly string[]

export interface UseKeyboardShortcutOptions {
  shortcut: KeyboardShortcutInput
  onTrigger: (event: KeyboardEvent) => void | Promise<void>
  enabled?: boolean
  target?: Document | Window | HTMLElement | null
  scopeRef?: RefObject<HTMLElement | null>
  eventType?: 'keydown' | 'keyup'
  preventDefault?: boolean
  stopPropagation?: boolean
  capture?: boolean
  allowRepeat?: boolean
  ignoreComposing?: boolean
}

interface ParsedShortcut {
  key: string | null
  ctrl: boolean
  meta: boolean
  alt: boolean
  shift: boolean
  mod: boolean
}

const MODIFIER_ALIASES: Record<string, keyof Omit<ParsedShortcut, 'key'>> = {
  ctrl: 'ctrl',
  control: 'ctrl',
  cmd: 'meta',
  command: 'meta',
  meta: 'meta',
  alt: 'alt',
  option: 'alt',
  shift: 'shift',
  mod: 'mod',
}

const KEY_ALIASES: Record<string, string> = {
  esc: 'escape',
  return: 'enter',
  spacebar: 'space',
  ' ': 'space',
}

const DISPLAY_KEY_LABELS: Record<string, string> = {
  enter: 'Enter',
  escape: 'Esc',
  tab: 'Tab',
  space: 'Space',
  backspace: 'Backspace',
  delete: 'Delete',
  arrowup: '↑',
  arrowdown: '↓',
  arrowleft: '←',
  arrowright: '→',
}

function normalizeKeyToken(value: string): string {
  const normalized = value.trim().toLowerCase()
  if (!normalized) return ''
  return KEY_ALIASES[normalized] ?? normalized
}

export function parseKeyboardShortcut(shortcut: string): ParsedShortcut {
  const parsed: ParsedShortcut = {
    key: null,
    ctrl: false,
    meta: false,
    alt: false,
    shift: false,
    mod: false,
  }

  for (const token of shortcut.split('+')) {
    const normalized = normalizeKeyToken(token)
    if (!normalized) continue

    const modifierKey = MODIFIER_ALIASES[normalized]
    if (modifierKey) {
      parsed[modifierKey] = true
      continue
    }

    parsed.key = normalized
  }

  return parsed
}

export function matchesKeyboardShortcut(event: KeyboardEvent, shortcut: string | ParsedShortcut): boolean {
  const parsed = typeof shortcut === 'string' ? parseKeyboardShortcut(shortcut) : shortcut
  if (!parsed.key) return false

  if (parsed.mod) {
    if (!(event.ctrlKey || event.metaKey)) return false
  } else {
    if (Boolean(event.ctrlKey) !== parsed.ctrl) return false
    if (Boolean(event.metaKey) !== parsed.meta) return false
  }

  if (Boolean(event.altKey) !== parsed.alt) return false
  if (Boolean(event.shiftKey) !== parsed.shift) return false

  return normalizeKeyToken(event.key) === parsed.key
}

function formatKeyLabel(key: string | null): string {
  if (!key) return ''
  if (DISPLAY_KEY_LABELS[key]) return DISPLAY_KEY_LABELS[key]
  if (key.length === 1) return key.toUpperCase()
  return key.charAt(0).toUpperCase() + key.slice(1)
}

export function formatShortcutLabel(shortcut: string): string {
  const parsed = parseKeyboardShortcut(shortcut)
  const parts: string[] = []

  if (parsed.mod) {
    parts.push('Ctrl/Cmd')
  } else {
    if (parsed.ctrl) parts.push('Ctrl')
    if (parsed.meta) parts.push('Cmd')
  }

  if (parsed.alt) parts.push('Alt')
  if (parsed.shift) parts.push('Shift')
  if (parsed.key) parts.push(formatKeyLabel(parsed.key))

  return parts.join('+')
}

export function formatShortcutLabels(shortcuts: KeyboardShortcutInput, separator: string = ' / '): string {
  const shortcutList = Array.isArray(shortcuts) ? shortcuts : [shortcuts]
  return shortcutList.map((shortcut) => formatShortcutLabel(shortcut)).join(separator)
}

function isNodeWithinScope(node: EventTarget | Element | null | undefined, scopeElement: HTMLElement | null): boolean {
  return !!scopeElement && node instanceof Node && scopeElement.contains(node)
}

function isEventWithinScope(event: KeyboardEvent, scopeElement: HTMLElement | null): boolean {
  if (!scopeElement) return true
  if (isNodeWithinScope(event.target, scopeElement)) return true
  if (typeof document !== 'undefined' && isNodeWithinScope(document.activeElement, scopeElement)) return true
  return false
}

export function useKeyboardShortcut({
  shortcut,
  onTrigger,
  enabled = true,
  target,
  scopeRef,
  eventType = 'keydown',
  preventDefault = true,
  stopPropagation = false,
  capture = true,
  allowRepeat = false,
  ignoreComposing = true,
}: UseKeyboardShortcutOptions): void {
  const callbackRef = useRef(onTrigger)

  useEffect(() => {
    callbackRef.current = onTrigger
  }, [onTrigger])

  const parsedShortcuts = useMemo(() => {
    const shortcutList = Array.isArray(shortcut) ? shortcut : [shortcut]
    return shortcutList
      .map(parseKeyboardShortcut)
      .filter((item) => Boolean(item.key))
  }, [shortcut])

  useEffect(() => {
    if (!enabled || parsedShortcuts.length === 0) return

    const resolvedTarget = target ?? (typeof document !== 'undefined' ? document : null)
    if (!resolvedTarget?.addEventListener) return

    const handleEvent = (event: Event) => {
      const keyboardEvent = event as KeyboardEvent

      if (ignoreComposing && keyboardEvent.isComposing) return
      if (!allowRepeat && keyboardEvent.repeat) return

      const scopeElement = scopeRef?.current ?? null
      if (scopeElement && !isEventWithinScope(keyboardEvent, scopeElement)) return

      const matched = parsedShortcuts.some((item) => matchesKeyboardShortcut(keyboardEvent, item))
      if (!matched) return

      if (preventDefault) keyboardEvent.preventDefault()
      if (stopPropagation) keyboardEvent.stopPropagation()

      void callbackRef.current(keyboardEvent)
    }

    resolvedTarget.addEventListener(eventType, handleEvent as EventListener, capture)

    return () => {
      resolvedTarget.removeEventListener(eventType, handleEvent as EventListener, capture)
    }
  }, [
    allowRepeat,
    capture,
    enabled,
    eventType,
    ignoreComposing,
    parsedShortcuts,
    preventDefault,
    scopeRef,
    stopPropagation,
    target,
  ])
}
