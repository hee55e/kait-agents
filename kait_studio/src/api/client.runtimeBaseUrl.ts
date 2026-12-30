import { shouldForceSameOriginApi, toApiV1BaseUrl } from '../utils/runtimeOrigin'

export const ELECTRON_APP_INFO_TIMEOUT_MS = 1200

export { shouldForceSameOriginApi, toApiV1BaseUrl }

export function withTimeout<T>(promise: Promise<T>, timeoutMs: number, label: string): Promise<T> {
  let timeoutHandle: ReturnType<typeof setTimeout> | null = null
  const timeoutPromise = new Promise<never>((_, reject) => {
    timeoutHandle = setTimeout(() => {
      reject(new Error(`${label} timed out after ${timeoutMs}ms`))
    }, timeoutMs)
  })

  return Promise.race([promise, timeoutPromise]).finally(() => {
    if (timeoutHandle !== null) {
      clearTimeout(timeoutHandle)
    }
  })
}
