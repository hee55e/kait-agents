export type MiniViewportSurfaceDensity = 'full' | 'compact' | 'tight'
export type MiniViewportSurfaceTone = 'default' | 'graph' | 'browser' | 'app'

const MINI_VIEWPORT_BASE_CARD_CLASS =
  'relative overflow-hidden border border-ide-border/70 bg-[var(--color-base)] panel-theme-stable'

const MINI_VIEWPORT_BASE_BADGE_CLASS =
  'rounded-full border border-ide-border/70 bg-[var(--color-base)] px-2 py-0.5 font-medium uppercase tracking-[0.12em]'

const MINI_VIEWPORT_BASE_ICON_BUTTON_CLASS =
  'pointer-events-auto inline-flex items-center justify-center rounded-full border border-ide-border/70 bg-[var(--color-base)] text-ide-muted transition-colors hover:bg-[var(--color-mantle)] hover:text-ide-text'

export const MINI_VIEWPORT_COMPANION_CARD_CLASS = `${MINI_VIEWPORT_BASE_CARD_CLASS} rounded-[22px]`
export const MINI_VIEWPORT_PREVIEW_FRAME_CLASS =
  'relative overflow-hidden border-b border-ide-border/60 bg-[var(--color-base)]'
export const MINI_VIEWPORT_TEXT_PREVIEW_CLASS =
  'flex h-full w-full items-start bg-[var(--color-mantle)]'
export const MINI_VIEWPORT_META_PREVIEW_CLASS =
  'flex h-full w-full items-center justify-between bg-[var(--color-mantle)]'
export const MINI_VIEWPORT_FALLBACK_PREVIEW_CLASS =
  'flex h-full w-full items-center justify-center bg-[var(--color-mantle)]'
export const MINI_VIEWPORT_SECTION_BADGE_CLASS = `${MINI_VIEWPORT_BASE_BADGE_CLASS} text-ide-muted`
export const MINI_VIEWPORT_OVERLAY_CHIP_CLASS =
  'rounded-full border border-ide-border/70 bg-[var(--color-base)] px-2 py-1 font-medium uppercase tracking-[0.14em] text-ide-muted'
export const MINI_VIEWPORT_OVERLAY_INFO_CLASS =
  'rounded-2xl border border-ide-border/70 bg-[var(--color-base)] px-3 py-2'
export const MINI_VIEWPORT_ICON_BUTTON_SMALL_CLASS = `${MINI_VIEWPORT_BASE_ICON_BUTTON_CLASS} h-7 w-7`
export const MINI_VIEWPORT_ICON_BUTTON_MEDIUM_CLASS = `${MINI_VIEWPORT_BASE_ICON_BUTTON_CLASS} h-9 w-9`
export const MINI_VIEWPORT_EDGE_HANDLE_CLASS =
  'pointer-events-auto inline-flex h-16 w-5 items-center justify-center rounded-full border border-ide-border/70 bg-[var(--color-base)] text-ide-muted transition-all duration-200 ease-out hover:bg-[var(--color-mantle)] hover:text-ide-text'
export const MINI_VIEWPORT_EMPTY_STATE_CLASS =
  'flex h-full min-h-0 items-center justify-center border border-ide-border/70 bg-[var(--color-mantle)] px-5 text-center panel-theme-stable'

export function getMiniViewportCardClass(density: MiniViewportSurfaceDensity): string {
  const radiusClass = density === 'tight'
    ? 'rounded-[18px]'
    : density === 'compact'
      ? 'rounded-[22px]'
      : 'rounded-[26px]'
  return `${MINI_VIEWPORT_BASE_CARD_CLASS} ${radiusClass}`
}

export function getMiniViewportPreviewRadiusClass(density: MiniViewportSurfaceDensity): string {
  return density === 'tight' ? 'rounded-[18px]' : 'rounded-[22px]'
}

export function getMiniViewportToneBadgeClass(tone: MiniViewportSurfaceTone): string {
  const base = `${MINI_VIEWPORT_BASE_BADGE_CLASS} border-transparent`
  if (tone === 'graph') return `${base} bg-ide-accent/10 text-ide-accent`
  if (tone === 'browser') return `${base} bg-sky-500/10 text-sky-500`
  if (tone === 'app') return `${base} bg-slate-400/10 text-slate-400`
  return `${base} bg-ide-accent/10 text-ide-accent`
}

export function getMiniViewportToneIconClass(tone: MiniViewportSurfaceTone): string {
  if (tone === 'graph') return 'text-ide-accent'
  if (tone === 'browser') return 'text-sky-500'
  if (tone === 'app') return 'text-slate-400'
  return 'text-ide-accent'
}
