import { isElectronRuntime } from '../utils/platform'

export type AnalyticsClientBucket = 'desktop' | 'cli' | 'extension' | 'cloud' | 'automation' | 'unknown'

export interface RequestAnalyticsMetadata extends Record<string, string> {
  analytics_client: AnalyticsClientBucket
  request_source: string
  request_platform: string
  request_surface: string
}

export interface BuildStudioRequestAnalyticsOptions {
  surface: string
  source?: string
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export function getStudioAnalyticsClientBucket(): AnalyticsClientBucket {
  return isElectronRuntime() ? 'desktop' : 'cloud'
}

export function getStudioRequestPlatform(): string {
  return isElectronRuntime() ? 'desktop' : 'web'
}

export function buildStudioRequestAnalytics(
  options: BuildStudioRequestAnalyticsOptions
): RequestAnalyticsMetadata {
  return {
    analytics_client: getStudioAnalyticsClientBucket(),
    request_source: normalizeText(options.source) || 'studio',
    request_platform: getStudioRequestPlatform(),
    request_surface: normalizeText(options.surface) || 'chat',
  }
}

export function mergeRequestAnalyticsMetadata(
  metadata: object | null | undefined,
  analytics: RequestAnalyticsMetadata
): Record<string, unknown> {
  const base = metadata && typeof metadata === 'object' ? { ...metadata } : {}
  return {
    ...base,
    ...analytics,
  }
}
