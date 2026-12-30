/**
 * v2 timeline flag — DEFAULT OFF (owner review 2026-07-20: the v2 skeleton's
 * visual quality is not yet at mockup level; legacy stays the daily renderer).
 * localStorage 'kait.timelineV2' = '1' opts in for v2 development preview.
 * Flip order per DESIGN.md G8: build → verify parity → reach mockup quality →
 * then flip default.
 */
const STORAGE_KEY = 'kait.timelineV2'

export function isTimelineV2Enabled(): boolean {
  try {
    if (typeof window === 'undefined') return false
    const raw = window.localStorage.getItem(STORAGE_KEY)
    return raw === '1' || raw === 'true'
  } catch {
    return false
  }
}

export function setTimelineV2Enabled(enabled: boolean): void {
  try {
    if (typeof window === 'undefined') return
    if (enabled) window.localStorage.setItem(STORAGE_KEY, '1')
    else window.localStorage.removeItem(STORAGE_KEY)
  } catch {
    // storage unavailable — flag stays off
  }
}
