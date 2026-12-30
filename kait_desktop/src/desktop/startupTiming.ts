type StartupTimingDetails = Record<string, unknown>

type StartupTimingLogger = Pick<Console, "log" | "warn" | "error">

function isStartupTimingEnabled(env: NodeJS.ProcessEnv = process.env): boolean {
  const raw = String(env["KAIT_STARTUP_TIMING"] ?? "").trim().toLowerCase()
  return ["1", "true", "yes", "y", "on"].includes(raw)
}

function createDesktopStartupTiming(logger: StartupTimingLogger = console, enabled = isStartupTimingEnabled()) {
  const start = Date.now()
  let sequence = 0

  function mark(label: string, details?: StartupTimingDetails): void {
    if (!enabled) return
    sequence += 1
    const elapsed = Math.max(0, Date.now() - start)
    if (details && Object.keys(details).length > 0) {
      logger.log(`[StartupTiming] #${sequence} +${elapsed}ms desktop:${label}`, details)
      return
    }
    logger.log(`[StartupTiming] #${sequence} +${elapsed}ms desktop:${label}`)
  }

  async function measure<T>(label: string, task: () => Promise<T>, details?: StartupTimingDetails): Promise<T> {
    mark(`${label}:start`, details)
    const segmentStart = Date.now()
    try {
      const result = await task()
      mark(`${label}:end`, { durationMs: Date.now() - segmentStart })
      return result
    } catch (error) {
      mark(`${label}:error`, {
        durationMs: Date.now() - segmentStart,
        error: error instanceof Error ? error.message : String(error),
      })
      throw error
    }
  }

  return { mark, measure }
}

module.exports = {
  createDesktopStartupTiming,
  isStartupTimingEnabled,
}
