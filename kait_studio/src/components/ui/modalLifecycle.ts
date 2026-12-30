import { useEffect, useRef, type RefObject } from 'react'

const MODAL_OPEN_ATTR = 'data-modal-open'
const MODAL_OPEN_COUNT_ATTR = 'data-modal-open-count'

interface ModalLifecycleEntry {
  id: number
  onEscape?: () => void
  restoreFocusTo: HTMLElement | null
  container: HTMLElement | null
  focusScopeId: string | null
  trapFocus: boolean
}

interface UseModalLifecycleOptions {
  open: boolean
  containerRef?: RefObject<HTMLElement | null>
  onEscape?: () => void
  autoFocus?: boolean
  restoreFocus?: boolean
  focusScopeId?: string
  trapFocus?: boolean
}

let nextEntryId = 1
const lifecycleStack: ModalLifecycleEntry[] = []
let previousBodyOverflow: string | null = null
let keydownListening = false

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'details > summary:first-of-type',
  'area[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  'iframe',
  'object',
  'embed',
  '[contenteditable]:not([contenteditable="false"])',
  '[tabindex]:not([tabindex="-1"])',
].join(',')

function isTabbableElement(element: HTMLElement): boolean {
  if (element.tabIndex < 0) return false
  if (element.matches(':disabled')) return false
  if (element.getAttribute('aria-disabled') === 'true') return false
  if (element.closest('[hidden], [inert], [aria-hidden="true"]')) return false

  const style = window.getComputedStyle(element)
  if (style.visibility === 'hidden' || style.visibility === 'collapse') return false
  for (let node: HTMLElement | null = element; node; node = node.parentElement) {
    if (node instanceof HTMLDetailsElement && !node.open) {
      const summary = Array.from(node.children).find((child) => child.tagName === 'SUMMARY')
      if (!summary?.contains(element)) return false
    }
    if (window.getComputedStyle(node).display === 'none') return false
  }
  return true
}

function getTabbableElements(container: HTMLElement, focusScopeId: string | null): HTMLElement[] {
  const candidates = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))

  if (focusScopeId && typeof document !== 'undefined') {
    const portalRoots = Array.from(
      document.body.querySelectorAll<HTMLElement>('[data-modal-focus-portal]')
    ).filter((element) => element.getAttribute('data-modal-focus-portal') === focusScopeId)

    for (const portalRoot of portalRoots) {
      if (portalRoot.matches(FOCUSABLE_SELECTOR)) candidates.push(portalRoot)
      candidates.push(...Array.from(portalRoot.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)))
    }
  }

  return Array.from(new Set(candidates)).filter(isTabbableElement)
}

function getBody(): HTMLElement | null {
  if (typeof document === 'undefined') return null
  return document.body
}

function syncBodyState(): void {
  const body = getBody()
  if (!body) return

  const count = lifecycleStack.length
  if (count === 0) {
    body.removeAttribute(MODAL_OPEN_COUNT_ATTR)
    body.removeAttribute(MODAL_OPEN_ATTR)
    if (previousBodyOverflow !== null) {
      body.style.overflow = previousBodyOverflow
      previousBodyOverflow = null
    }
    return
  }

  if (previousBodyOverflow === null) {
    previousBodyOverflow = body.style.overflow
  }
  body.style.overflow = 'hidden'
  body.setAttribute(MODAL_OPEN_COUNT_ATTR, String(count))
  body.setAttribute(MODAL_OPEN_ATTR, 'true')
}

function handleGlobalKeyDown(event: KeyboardEvent): void {
  const topmost = lifecycleStack.at(-1)
  if (!topmost) return

  if (event.key === 'Escape' && topmost.onEscape) {
    event.preventDefault()
    event.stopImmediatePropagation()
    topmost.onEscape()
  }
}

// Let controls consume Tab (for example code indentation) before containing focus.
// Escape stays in capture phase so only the topmost modal dismisses.
function handleGlobalTabKeyDown(event: KeyboardEvent): void {
  const topmost = lifecycleStack.at(-1)
  if (event.defaultPrevented || event.key !== 'Tab' || !topmost?.trapFocus || !topmost.container) return

  const tabbable = getTabbableElements(topmost.container, topmost.focusScopeId)
  event.preventDefault()
  event.stopImmediatePropagation()

  if (tabbable.length === 0) {
    topmost.container.focus()
    return
  }

  const activeElement = document.activeElement instanceof HTMLElement
    ? document.activeElement
    : null
  const activeIndex = activeElement ? tabbable.indexOf(activeElement) : -1
  const nextIndex = event.shiftKey
    ? activeIndex <= 0 ? tabbable.length - 1 : activeIndex - 1
    : activeIndex < 0 || activeIndex === tabbable.length - 1 ? 0 : activeIndex + 1
  tabbable[nextIndex]?.focus()
}

function syncKeydownListener(): void {
  if (typeof window === 'undefined') return
  const shouldListen = lifecycleStack.length > 0
  if (shouldListen && !keydownListening) {
    window.addEventListener('keydown', handleGlobalKeyDown, true)
    window.addEventListener('keydown', handleGlobalTabKeyDown)
    keydownListening = true
  } else if (!shouldListen && keydownListening) {
    window.removeEventListener('keydown', handleGlobalKeyDown, true)
    window.removeEventListener('keydown', handleGlobalTabKeyDown)
    keydownListening = false
  }
}

function removeEntry(id: number): ModalLifecycleEntry | null {
  const index = lifecycleStack.findIndex((entry) => entry.id === id)
  if (index < 0) return null
  const [entry] = lifecycleStack.splice(index, 1)
  return entry || null
}

export function acquireModalLifecycle(options: {
  onEscape?: () => void
  restoreFocus?: boolean
  container?: HTMLElement | null
  focusScopeId?: string
  trapFocus?: boolean
} = {}): () => void {
  const activeElement = typeof document !== 'undefined' && document.activeElement instanceof HTMLElement
    ? document.activeElement
    : null
  const entry: ModalLifecycleEntry = {
    id: nextEntryId++,
    onEscape: options.onEscape,
    restoreFocusTo: options.restoreFocus === false ? null : activeElement,
    container: options.container ?? null,
    focusScopeId: options.focusScopeId ?? null,
    trapFocus: options.trapFocus === true,
  }

  lifecycleStack.push(entry)
  syncBodyState()
  syncKeydownListener()

  let released = false
  return () => {
    if (released) return
    released = true
    const wasTopmost = lifecycleStack.at(-1)?.id === entry.id
    const removed = removeEntry(entry.id)
    syncBodyState()
    syncKeydownListener()

    if (wasTopmost && removed?.restoreFocusTo?.isConnected) {
      removed.restoreFocusTo.focus()
    }
  }
}

export function useModalLifecycle({
  open,
  containerRef,
  onEscape,
  autoFocus = true,
  restoreFocus = true,
  focusScopeId,
  trapFocus = false,
}: UseModalLifecycleOptions): void {
  const onEscapeRef = useRef(onEscape)

  useEffect(() => {
    onEscapeRef.current = onEscape
  }, [onEscape])

  useEffect(() => {
    if (!open) return

    const release = acquireModalLifecycle({
      onEscape: () => onEscapeRef.current?.(),
      restoreFocus,
      container: containerRef?.current,
      focusScopeId,
      trapFocus,
    })
    if (autoFocus) {
      containerRef?.current?.focus()
    }
    return release
  }, [autoFocus, containerRef, focusScopeId, open, restoreFocus, trapFocus])
}

export const modalLifecycleAttrs = {
  open: MODAL_OPEN_ATTR,
  count: MODAL_OPEN_COUNT_ATTR,
}

export function getModalLifecycleDepth(): number {
  return lifecycleStack.length
}
