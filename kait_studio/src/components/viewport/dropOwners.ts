const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

export function resolveViewportDropOwner(target: EventTarget | null): string | null {
  if (!(target instanceof Element)) return null
  const owner = target.closest('[data-viewport-drop-owner]')?.getAttribute('data-viewport-drop-owner')
  return normalizeText(owner) || null
}

export function shouldBypassViewportRootDrop(
  target: EventTarget | null,
  activeViewportType?: string | null
): boolean {
  if (normalizeText(activeViewportType) === 'browser') return true
  return resolveViewportDropOwner(target) !== null
}
