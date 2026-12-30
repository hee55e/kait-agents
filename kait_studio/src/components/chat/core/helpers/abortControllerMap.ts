export type AbortControllerMap = Map<string, AbortController>

function abortControllerSafely(controller: AbortController): void {
  try {
    controller.abort()
  } catch {
    // Ignore abort errors while cleaning up controller maps.
  }
}

export function abortControllerMapEntry(
  controllers: AbortControllerMap,
  key: string,
): boolean {
  const controller = controllers.get(key)
  if (!controller) return false
  abortControllerSafely(controller)
  controllers.delete(key)
  return true
}

export function abortControllerMapEntries(
  controllers: AbortControllerMap,
  options: { exceptKey?: string | null } = {},
): number {
  const keys = Array.from(controllers.keys())
  let abortedCount = 0
  keys.forEach((key) => {
    if (options.exceptKey && key === options.exceptKey) return
    if (abortControllerMapEntry(controllers, key)) {
      abortedCount += 1
    }
  })
  return abortedCount
}
