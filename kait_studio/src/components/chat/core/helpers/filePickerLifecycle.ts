const FILE_PICKER_INTENT_UNTIL_KEY = '__kait_file_picker_intent_until__'
const DEFAULT_FILE_PICKER_GRACE_MS = 15_000

function resolveIntentWindow(): (Window & { [FILE_PICKER_INTENT_UNTIL_KEY]?: number }) | null {
  if (typeof window === 'undefined') return null
  return window as Window & { [FILE_PICKER_INTENT_UNTIL_KEY]?: number }
}

export function markTransientFilePickerIntent(graceMs = DEFAULT_FILE_PICKER_GRACE_MS): void {
  const targetWindow = resolveIntentWindow()
  if (!targetWindow) return
  const nextGraceMs = Number.isFinite(graceMs) ? Math.max(1_000, Math.trunc(graceMs)) : DEFAULT_FILE_PICKER_GRACE_MS
  targetWindow[FILE_PICKER_INTENT_UNTIL_KEY] = Date.now() + nextGraceMs
}

export function clearTransientFilePickerIntent(): void {
  const targetWindow = resolveIntentWindow()
  if (!targetWindow) return
  delete targetWindow[FILE_PICKER_INTENT_UNTIL_KEY]
}

export function hasTransientFilePickerIntent(): boolean {
  const targetWindow = resolveIntentWindow()
  if (!targetWindow) return false
  const until = targetWindow[FILE_PICKER_INTENT_UNTIL_KEY]
  if (typeof until !== 'number' || !Number.isFinite(until) || until <= 0) return false
  if (until <= Date.now()) {
    delete targetWindow[FILE_PICKER_INTENT_UNTIL_KEY]
    return false
  }
  return true
}
