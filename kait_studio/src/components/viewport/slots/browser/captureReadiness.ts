import type { BrowserRuntimeContext } from '../../../binding/browserContext'

export interface CaptureReadinessSample {
  url: string
  documentReadyState: string
  pendingImageCount: number
  scrollX: number
  scrollY: number
}

interface WaitForStableCaptureContextArgs {
  resolveRuntimeContext: () => Promise<BrowserRuntimeContext | null>
  maxWaitMs?: number
  settleMs?: number
  sleep?: (ms: number) => Promise<void>
}

function toNumber(value: unknown): number {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  const normalized = Number(value)
  return Number.isFinite(normalized) ? normalized : 0
}

function toText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value == null) return ''
  return String(value)
}

function defaultSleep(ms: number): Promise<void> {
  return new Promise((resolve) => globalThis.setTimeout(resolve, ms))
}

export function extractCaptureReadinessSample(
  runtimeContext: BrowserRuntimeContext | null | undefined
): CaptureReadinessSample | null {
  const state = runtimeContext?.state
  if (!state || typeof state !== 'object') return null

  return {
    url: toText(state.url).trim(),
    documentReadyState: toText(state.documentReadyState).trim().toLowerCase(),
    pendingImageCount: Math.max(0, toNumber(state.pendingImageCount)),
    scrollX: toNumber(state.scrollX),
    scrollY: toNumber(state.scrollY),
  }
}

export function isCaptureReadinessReady(sample: CaptureReadinessSample | null | undefined): boolean {
  if (!sample) return false
  if (!sample.url) return false
  if (sample.documentReadyState === 'loading') return false
  return sample.pendingImageCount === 0
}

export function isCaptureReadinessStable(
  previous: CaptureReadinessSample | null | undefined,
  next: CaptureReadinessSample | null | undefined
): boolean {
  if (!previous || !next) return false
  return (
    previous.url === next.url &&
    previous.documentReadyState === next.documentReadyState &&
    previous.pendingImageCount === next.pendingImageCount &&
    previous.scrollX === next.scrollX &&
    previous.scrollY === next.scrollY
  )
}

export async function waitForStableCaptureContext({
  resolveRuntimeContext,
  maxWaitMs = 900,
  settleMs = 80,
  sleep = defaultSleep,
}: WaitForStableCaptureContextArgs): Promise<BrowserRuntimeContext | null> {
  const startedAt = Date.now()
  let latestContext = await resolveRuntimeContext()
  let latestSample = extractCaptureReadinessSample(latestContext)

  while (Date.now() - startedAt < maxWaitMs) {
    if (isCaptureReadinessReady(latestSample)) {
      await sleep(settleMs)
      const nextContext = await resolveRuntimeContext()
      const nextSample = extractCaptureReadinessSample(nextContext)
      if (isCaptureReadinessReady(nextSample) && isCaptureReadinessStable(latestSample, nextSample)) {
        return nextContext
      }
      latestContext = nextContext
      latestSample = nextSample
      continue
    }

    await sleep(settleMs)
    latestContext = await resolveRuntimeContext()
    latestSample = extractCaptureReadinessSample(latestContext)
  }

  return latestContext
}
