import type { ReactNode } from 'react'

import { translate, useTranslation, type TranslationKey } from '../../../../locales'

type NativeToolMetadataTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const nativeMetadataKey = (suffix: string): TranslationKey => `toolSegments.nativeMetadata.${suffix}` as TranslationKey

const PROVIDER_LABELS: Record<string, string> = {
  anthropic: 'Claude',
  claude: 'Claude',
  gemini: 'Gemini',
  google: 'Google',
  grok: 'Grok',
  openai: 'OpenAI',
  x: 'X',
}

const USAGE_VISIBILITY_LABEL_KEYS: Record<string, TranslationKey> = {
  exact: nativeMetadataKey('usageVisibility.exact'),
  provider_usage: nativeMetadataKey('usageVisibility.providerUsage'),
  estimated: nativeMetadataKey('usageVisibility.estimated'),
  opaque: nativeMetadataKey('usageVisibility.opaque'),
}

function normalizeString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized || null
}

export function formatNativeToolProviderLabel(value: unknown): string | null {
  const normalized = normalizeString(value)
  if (!normalized) return null
  const key = normalized.toLowerCase()
  return PROVIDER_LABELS[key] || normalized
}

export function formatUsageVisibilityLabel(
  value: unknown,
  t: NativeToolMetadataTranslator = (key) => translate(key)
): string | null {
  const normalized = normalizeString(value)
  if (!normalized) return null
  const key = normalized.toLowerCase()
  const labelKey = USAGE_VISIBILITY_LABEL_KEYS[key]
  return labelKey ? t(labelKey) : normalized
}

function shouldDisplayAttribution(value: unknown): boolean {
  const normalized = normalizeString(value)
  if (!normalized) return false
  return normalized.toLowerCase() !== 'unknown'
}

export interface NativeToolMetadataBadgesProps {
  provider?: unknown
  nativeToolProvider?: unknown
  attributionProvider?: unknown
  usageObservability?: unknown
  showRuntimeProvider?: boolean
}

export function NativeToolMetadataBadges({
  provider,
  nativeToolProvider,
  attributionProvider,
  usageObservability,
  showRuntimeProvider = false,
}: NativeToolMetadataBadgesProps): ReactNode {
  const { t } = useTranslation()
  const runtimeProviderLabel = formatNativeToolProviderLabel(provider)
  const nativeProviderLabel = formatNativeToolProviderLabel(nativeToolProvider)
  const attributionLabel = shouldDisplayAttribution(attributionProvider)
    ? formatNativeToolProviderLabel(attributionProvider)
    : null
  const usageLabel = formatUsageVisibilityLabel(usageObservability, t)
  const shouldShowNativeOwner = Boolean(nativeProviderLabel)

  if (!showRuntimeProvider && !shouldShowNativeOwner && !attributionLabel && !usageLabel) {
    return null
  }

  return (
    <div className="chat-native-metadata">
      {showRuntimeProvider && runtimeProviderLabel && (
        <span>{t(nativeMetadataKey('labels.runtime'))}: {runtimeProviderLabel}</span>
      )}
      {shouldShowNativeOwner && nativeProviderLabel && (
        <span>{t(nativeMetadataKey('labels.nativeOwner'))}: {nativeProviderLabel}</span>
      )}
      {attributionLabel && (
        <span>{t(nativeMetadataKey('labels.attribution'))}: {attributionLabel}</span>
      )}
      {usageLabel && (
        <span>{t(nativeMetadataKey('labels.usageVisibility'))}: {usageLabel}</span>
      )}
    </div>
  )
}
