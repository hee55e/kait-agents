import type { TranslationKey, UseTranslationReturn } from '../locales'

type Translate = UseTranslationReturn['t']

const BACKEND_WARNING_KEY_TO_TRANSLATION: Record<string, TranslationKey> = {
  'provider_schema.model_unverified': 'modelCompat.customModelUnverifiedGeneric',
  'provider_schema.option_unverified_keep_disabled': 'modelCompat.optionUnverifiedKeepDisabled',
  'provider_schema.option_unsupported_for_model': 'modelCompat.optionUnsupportedFallback',
}

export function resolveModelCompatWarning(
  t: Translate,
  warning?: string | null,
  warningI18nKey?: string | null
): string | undefined {
  if (warningI18nKey) {
    const mapped = BACKEND_WARNING_KEY_TO_TRANSLATION[warningI18nKey]
    if (mapped) {
      return t(mapped)
    }
  }
  return warning || undefined
}
