import { useCallback, useMemo } from 'react'
import { create } from 'zustand'
import { persist } from 'zustand/middleware'

import ko from './ko.json'
import en from './en.json'

const LOCALE_STORAGE_KEY = 'kait-locale'

export const SUPPORTED_LOCALES = ['ko', 'en'] as const
export type Locale = (typeof SUPPORTED_LOCALES)[number]
export type LocaleResource = typeof ko
export const DEFAULT_LOCALE: Locale = 'ko'
export const FALLBACK_LOCALE: Locale = 'en'

type Primitive = string | number | boolean | null | undefined
type LeafDotKeys<T> = T extends Primitive
  ? never
  : {
      [K in keyof T & string]: T[K] extends Primitive ? K : `${K}.${LeafDotKeys<T[K]>}`
    }[keyof T & string]

export type TranslationKey = LeafDotKeys<LocaleResource>

interface TranslationStore {
  locale: Locale
  setLocale: (locale: Locale) => void
}

const resources: Record<Locale, LocaleResource> = {
  ko,
  en,
}

const isLocale = (value: unknown): value is Locale =>
  typeof value === 'string' && (SUPPORTED_LOCALES as readonly string[]).includes(value)

const normalizeLocale = (value: unknown): Locale | null => {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase().replace(/_/g, '-')
  if (isLocale(normalized)) return normalized
  if (normalized.startsWith('ko-')) return 'ko'
  if (normalized.startsWith('en-')) return 'en'
  return null
}

export const resolveLocale = (value: unknown, fallback: Locale = DEFAULT_LOCALE): Locale => {
  return normalizeLocale(value) ?? fallback
}

const syncDocumentLocale = (locale: Locale): void => {
  if (typeof document === 'undefined') return
  document.documentElement.lang = locale
  document.documentElement.setAttribute('data-locale', locale)
}

const readStoredLocale = (): Locale | null => {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(LOCALE_STORAGE_KEY)
    const direct = normalizeLocale(raw)
    if (direct || !raw) return direct
    const parsed = JSON.parse(raw) as { state?: { locale?: unknown }; locale?: unknown } | null
    return normalizeLocale(parsed?.state?.locale) ?? normalizeLocale(parsed?.locale)
  } catch {
    return null
  }
}

const detectBrowserLocale = (): Locale | null => {
  if (typeof navigator === 'undefined') return null
  const candidates = [...(navigator.languages || []), navigator.language]
  for (const candidate of candidates) {
    const resolved = normalizeLocale(candidate)
    if (resolved) return resolved
  }
  return null
}

const getInitialLocale = (): Locale => {
  if (typeof window === 'undefined') return DEFAULT_LOCALE
  return readStoredLocale() ?? detectBrowserLocale() ?? DEFAULT_LOCALE
}

export const useLocaleStore = create<TranslationStore>()(
  persist(
    (set, get) => ({
      locale: getInitialLocale(),
      setLocale: (nextLocale) => {
        const locale = resolveLocale(nextLocale, get().locale)
        set({ locale })
        syncDocumentLocale(locale)
      },
    }),
    {
      name: LOCALE_STORAGE_KEY,
      partialize: (state) => ({ locale: state.locale }),
      merge: (persistedState, currentState) => ({
        ...currentState,
        locale: resolveLocale((persistedState as { locale?: unknown } | null)?.locale, currentState.locale),
      }),
      onRehydrateStorage: () => (state) => {
        const locale = resolveLocale(state?.locale, getInitialLocale())
        syncDocumentLocale(locale)
      },
    }
  )
)

if (typeof window !== 'undefined') {
  syncDocumentLocale(useLocaleStore.getState().locale)
}

const getNestedString = (obj: Record<string, unknown>, path: string): string | null => {
  const keys = path.split('.')
  let current: unknown = obj

  for (const key of keys) {
    if (current && typeof current === 'object' && key in current) {
      current = (current as Record<string, unknown>)[key]
      continue
    }
    return null
  }

  return typeof current === 'string' ? current : null
}

const interpolate = (template: string, params?: Record<string, string | number>): string => {
  if (!params) return template
  return template.replace(/{{\s*([a-zA-Z0-9_.-]+)\s*}}/g, (placeholder, key: string) =>
    Object.prototype.hasOwnProperty.call(params, key) ? String(params[key]) : placeholder
  )
}

const getMessage = (locale: Locale, key: string): string | null => {
  const localized = getNestedString(resources[locale] as Record<string, unknown>, key)
  if (localized !== null) return localized

  if (locale !== FALLBACK_LOCALE) {
    return getNestedString(resources[FALLBACK_LOCALE] as Record<string, unknown>, key)
  }

  return null
}

const missingTranslationWarned = new Set<string>()

export const translate = (
  key: TranslationKey,
  locale: Locale = DEFAULT_LOCALE,
  params?: Record<string, string | number>
): string => {
  const normalizedLocale = resolveLocale(locale, DEFAULT_LOCALE)
  const message = getMessage(normalizedLocale, key)

  if (message === null) {
    const warnKey = `${normalizedLocale}:${key}`
    if (import.meta.env.DEV && !missingTranslationWarned.has(warnKey)) {
      missingTranslationWarned.add(warnKey)
      console.warn(`[i18n] Missing translation key "${key}" for locale "${normalizedLocale}"`)
    }
    return key
  }

  return interpolate(message, params)
}

export const getLocaleLabel = (locale: Locale, displayLocale: Locale = DEFAULT_LOCALE): string => {
  return translate(`language.${locale}`, displayLocale)
}

export interface UseTranslationReturn {
  t: (key: TranslationKey, params?: Record<string, string | number>) => string
  locale: Locale
  setLocale: (locale: Locale) => void
  locales: readonly Locale[]
  getLocaleLabel: (locale: Locale) => string
}

export function useTranslation(): UseTranslationReturn {
  const locale = useLocaleStore((state) => state.locale)
  const setLocaleStore = useLocaleStore((state) => state.setLocale)
  const t = useCallback(
    (key: TranslationKey, params?: Record<string, string | number>) => translate(key, locale, params),
    [locale]
  )
  const getLocaleLabelForCurrent = useCallback(
    (targetLocale: Locale) => getLocaleLabel(targetLocale, locale),
    [locale]
  )

  return useMemo<UseTranslationReturn>(
    () => ({
      t,
      locale,
      setLocale: setLocaleStore,
      locales: SUPPORTED_LOCALES,
      getLocaleLabel: getLocaleLabelForCurrent,
    }),
    [t, locale, setLocaleStore, getLocaleLabelForCurrent]
  )
}

export { ko, en }
export default useTranslation
