import { memo, useCallback, useEffect, useState } from 'react'
import { AlertCircle, Circle, Puzzle, ToggleLeft, ToggleRight } from 'lucide-react'

import useTranslation, { type TranslationKey } from '../../../../locales'

type ProfileCategory = 'authenticated' | 'research'
type ExtensionTone = 'active' | 'on' | 'off' | 'locked'
type KnownExtensionKey = 'contentBlocking' | 'pageTranslation'
type TranslateFn = (key: TranslationKey, params?: Record<string, string | number>) => string

interface ManagedExtensionItem {
  id: string
  title: string
  description: string
  capability: string
  runtimeStatus: string
  requestedEnabled: boolean
  effectiveEnabled: boolean
  policyLocked: boolean
  policyReason?: string | null
  runtimeReason?: string | null
  updatedAt?: string
}

interface ManagedExtensionState {
  version: number
  updatedAt: string
  profileName: string
  profileCategory: ProfileCategory
  policy: {
    managedExtensionsAllowed: boolean
    defaultDisabled: boolean
    summary: string
  }
  items: ManagedExtensionItem[]
}

interface BrowserExtensionRegistryPanelProps {
  profileName: string
  incognito: boolean
}

interface ExtensionCopy {
  title: string
  description: string
  capabilityLabel: string
}

interface ExtensionStatusView {
  label: string
  tone: ExtensionTone
  description: string
}

const tk = (key: string): TranslationKey => key as TranslationKey

function getBrowserApi(): KaitDesktopAPI['browser'] | null {
  const desktop = window.kaitDesktop as unknown as KaitDesktopAPI | undefined
  return desktop?.browser || null
}

function coerceManagedExtensionState(value: unknown): ManagedExtensionState | null {
  if (!value || typeof value !== 'object') return null
  const candidate = value as Partial<ManagedExtensionState>
  if (candidate.profileCategory !== 'authenticated' && candidate.profileCategory !== 'research') return null
  if (!candidate.policy || typeof candidate.policy !== 'object') return null
  if (!Array.isArray(candidate.items)) return null
  return candidate as ManagedExtensionState
}

function normalizeRuntimeStatus(value: unknown): string {
  const normalized = String(value || '').trim().toLowerCase()
  return normalized || 'unknown'
}

function getKnownExtensionKey(id: string): KnownExtensionKey | null {
  switch (String(id || '').trim().toLowerCase()) {
    case 'content_blocking':
      return 'contentBlocking'
    case 'page_translation':
      return 'pageTranslation'
    default:
      return null
  }
}

function humanizeCapability(value: unknown): string {
  const normalized = String(value || '').trim()
  if (!normalized) return ''
  return normalized
    .split(/[_-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

function getExtensionCopy(item: ManagedExtensionItem, t: TranslateFn): ExtensionCopy {
  const knownKey = getKnownExtensionKey(item.id)
  if (knownKey) {
    return {
      title: t(tk(`browserExtensions.items.${knownKey}.title`)),
      description: t(tk(`browserExtensions.items.${knownKey}.description`)),
      capabilityLabel: t(tk(`browserExtensions.items.${knownKey}.capability`)),
    }
  }

  return {
    title: item.title || item.id,
    description: t('browserExtensions.items.generic.description'),
    capabilityLabel: humanizeCapability(item.capability) || t('browserExtensions.items.generic.capability'),
  }
}

function getRuntimeStatusLabel(runtimeStatus: string, t: TranslateFn): string {
  switch (normalizeRuntimeStatus(runtimeStatus)) {
    case 'active':
      return t('browserExtensions.meta.runtimeStatuses.active')
    case 'installed':
      return t('browserExtensions.meta.runtimeStatuses.installed')
    case 'planned':
      return t('browserExtensions.meta.runtimeStatuses.planned')
    case 'disabled':
      return t('browserExtensions.meta.runtimeStatuses.disabled')
    case 'unavailable':
      return t('browserExtensions.meta.runtimeStatuses.unavailable')
    default:
      return t('browserExtensions.meta.runtimeStatuses.unknown')
  }
}

function getPolicySummary(registry: ManagedExtensionState, t: TranslateFn): string {
  if (!registry.policy.managedExtensionsAllowed) return t('browserExtensions.policy.summary.disallowed')
  return registry.profileCategory === 'authenticated'
    ? t('browserExtensions.policy.summary.authenticated')
    : t('browserExtensions.policy.summary.research')
}

function getProfileCategoryLabel(profileCategory: ProfileCategory, t: TranslateFn): string {
  return profileCategory === 'authenticated'
    ? t('browserExtensions.profile.categories.authenticated')
    : t('browserExtensions.profile.categories.research')
}

function getExtensionStatus(item: ManagedExtensionItem, t: TranslateFn): ExtensionStatusView {
  if (item.policyLocked) {
    return {
      label: t('browserExtensions.status.policyOff'),
      tone: 'locked',
      description: t('browserExtensions.status.descriptions.locked'),
    }
  }

  if (!item.requestedEnabled) {
    return {
      label: t('browserExtensions.status.off'),
      tone: 'off',
      description: t('browserExtensions.status.descriptions.off'),
    }
  }

  if (item.effectiveEnabled) {
    return {
      label: t('browserExtensions.status.active'),
      tone: 'active',
      description: t('browserExtensions.status.descriptions.active'),
    }
  }

  return {
    label: t('browserExtensions.status.on'),
    tone: 'on',
    description: t('browserExtensions.status.descriptions.on'),
  }
}

function getStatusClassName(tone: ExtensionTone): string {
  return `browser-extension-status--${tone}`
}

function getToggleLabel(item: ManagedExtensionItem, isBusy: boolean, t: TranslateFn): string {
  if (isBusy) return t('browserExtensions.actions.saving')
  if (item.policyLocked) return t('browserExtensions.actions.locked')
  return item.requestedEnabled ? t('browserExtensions.values.on') : t('browserExtensions.values.off')
}

function getToggleTitle(item: ManagedExtensionItem, copy: ExtensionCopy, t: TranslateFn): string {
  if (item.policyLocked) return item.policyReason || t('browserExtensions.actions.policyLockedTitle')
  const action = item.requestedEnabled
    ? t('browserExtensions.actions.turnOff')
    : t('browserExtensions.actions.turnOn')
  return t('browserExtensions.actions.toggleAria', { action, title: copy.title })
}

function BrowserExtensionRegistryPanel({ profileName, incognito }: BrowserExtensionRegistryPanelProps) {
  const { t } = useTranslation()
  const [registry, setRegistry] = useState<ManagedExtensionState | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [busyKey, setBusyKey] = useState<string | null>(null)

  const loadRegistry = useCallback(async (options?: { silent?: boolean }) => {
    if (incognito) {
      setRegistry(null)
      setError(null)
      setIsLoading(false)
      return
    }

    const api = getBrowserApi()
    if (!api?.extensions) {
      setRegistry(null)
      setError(t('browserExtensions.errors.apiUnavailable'))
      setIsLoading(false)
      return
    }

    // Only the first load presents the loading state. A recovery refresh after a failed
    // update must keep the current rows mounted, otherwise the panel flickers.
    if (!options?.silent) setIsLoading(true)
    setError(null)
    try {
      const result = await api.extensions.list(profileName)
      if (!result.success) {
        setRegistry(null)
        setError(result.error || t('browserExtensions.errors.loadFailed'))
        return
      }

      const nextState = coerceManagedExtensionState(result.state)
      if (!nextState) {
        setRegistry(null)
        setError(t('browserExtensions.errors.invalidPayload'))
        return
      }

      setRegistry(nextState)
    } catch (loadError) {
      setRegistry(null)
      setError(loadError instanceof Error ? loadError.message : String(loadError))
    } finally {
      setIsLoading(false)
    }
  }, [incognito, profileName, t])

  const refreshRegistry = useCallback(() => loadRegistry({ silent: true }), [loadRegistry])

  useEffect(() => {
    void loadRegistry()
  }, [loadRegistry])

  const setProfileCategory = useCallback(async (nextCategory: ProfileCategory) => {
    const api = getBrowserApi()
    if (!api?.extensions) return

    setBusyKey(`category:${nextCategory}`)
    setError(null)
    try {
      const result = await api.extensions.setProfileCategory(profileName, nextCategory)
      if (!result.success) {
        setError(result.error || t('browserExtensions.errors.policyUpdateFailed'))
        return
      }

      const nextState = coerceManagedExtensionState(result.state)
      if (nextState) {
        setRegistry(nextState)
        return
      }

      await refreshRegistry()
    } catch (updateError) {
      setError(updateError instanceof Error ? updateError.message : String(updateError))
    } finally {
      setBusyKey(null)
    }
  }, [profileName, refreshRegistry, t])

  const toggleRequestedEnabled = useCallback(async (item: ManagedExtensionItem) => {
    const api = getBrowserApi()
    if (!api?.extensions) return

    setBusyKey(`item:${item.id}`)
    setError(null)
    try {
      const result = await api.extensions.update(profileName, item.id, {
        requestedEnabled: !item.requestedEnabled,
      })
      if (!result.success) {
        setError(result.error || t('browserExtensions.errors.preferenceUpdateFailed'))
        return
      }

      const nextState = coerceManagedExtensionState(result.state)
      if (nextState) {
        setRegistry(nextState)
        return
      }

      await refreshRegistry()
    } catch (updateError) {
      setError(updateError instanceof Error ? updateError.message : String(updateError))
    } finally {
      setBusyKey(null)
    }
  }, [profileName, refreshRegistry, t])

  if (incognito) {
    return (
      <div className="browser-extension-panel browser-extension-panel--notice mx-1 mt-1 rounded-xl border px-3 py-3 text-xs text-ide-muted">
        <div className="flex items-center gap-2">
          <Puzzle size={14} className="browser-extension-muted-icon shrink-0" />
          <span>{t('browserExtensions.incognitoNotice')}</span>
        </div>
      </div>
    )
  }

  return (
    <div className="browser-extension-panel mx-1 mt-1 rounded-xl border px-3 py-3">
      {isLoading && (
        <div className="browser-extension-loading flex items-center justify-between gap-3 rounded-xl px-2.5 py-2 text-xs text-ide-muted">
          <span>{t('browserExtensions.loading')}</span>
          <span className="browser-extension-loading__pulse" aria-hidden="true" />
        </div>
      )}

      {error && (
        <div className="browser-extension-panel__error mt-2 flex items-start gap-1.5 rounded border px-2 py-1 text-[11px]">
          <AlertCircle size={12} className="mt-0.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {!isLoading && registry && (
        <>
          <section className="browser-extension-controlbar rounded-xl border p-2" aria-label={t('browserExtensions.profile.modeLabel')}>
            <div className="mb-2 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="browser-extension-panel__eyebrow text-[10px] font-medium uppercase tracking-[0.14em]">
                  {t('browserExtensions.profile.modeLabel')}
                </div>
                <div className="mt-0.5 truncate text-sm font-medium text-ide-text">
                  {getProfileCategoryLabel(registry.profileCategory, t)}
                </div>
              </div>
              <div className="shrink-0 rounded-full px-2 py-0.5 text-[10px] text-ide-muted">
                {t('browserExtensions.summary.itemCount', { count: registry.items.length })}
              </div>
            </div>

            <div className="browser-extension-profile-switch grid grid-cols-2 gap-1 rounded-full border p-1">
              {(['authenticated', 'research'] as const).map((category) => {
                const isActive = registry.profileCategory === category
                return (
                  <button
                    key={category}
                    type="button"
                    aria-pressed={isActive}
                    onClick={() => void setProfileCategory(category)}
                    disabled={busyKey !== null}
                    className={`browser-extension-profile-switch__button rounded-full px-2 py-1 text-xs transition-[background-color,color,transform,box-shadow] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.98] ${isActive
                      ? 'browser-extension-profile-switch__button--active'
                      : 'hover:bg-ide-hover/75'
                      } disabled:cursor-not-allowed disabled:opacity-60`}
                    title={t(tk(`browserExtensions.profile.categoryHelp.${category}`))}
                  >
                    {getProfileCategoryLabel(category, t)}
                  </button>
                )
              })}
            </div>
          </section>

          <div className="browser-extension-policy mt-2 rounded-lg px-2.5 py-2 text-[11px] leading-4 text-ide-muted">
            <span className="font-medium text-ide-text">
              {t('browserExtensions.policy.defaultPrefix')}: {registry.policy.defaultDisabled ? t('browserExtensions.values.off') : t('browserExtensions.values.on')}.
            </span>{' '}
            {getPolicySummary(registry, t)}
          </div>

          <div className="browser-extension-list mt-2 overflow-hidden rounded-xl border" role="list" aria-label={t('browserExtensions.list.ariaLabel')}>
            {registry.items.length === 0 ? (
              <div className="browser-extension-empty px-3 py-5 text-center text-xs text-ide-muted">
                <div className="font-medium text-ide-text">{t('browserExtensions.empty.title')}</div>
                <div className="mt-1">{t('browserExtensions.empty.description')}</div>
              </div>
            ) : registry.items.map((item) => {
              const isBusy = busyKey === `item:${item.id}`
              const status = getExtensionStatus(item, t)
              const copy = getExtensionCopy(item, t)
              const runtimeLabel = getRuntimeStatusLabel(item.runtimeStatus, t)
              const isToggleDisabled = item.policyLocked || isBusy || busyKey?.startsWith('category:') === true

              return (
                <article
                  key={item.id}
                  className="browser-extension-row grid grid-cols-[minmax(0,1fr)_auto] items-start gap-3 px-2.5 py-2.5"
                  role="listitem"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Circle size={7} className={`browser-extension-row__dot ${getStatusClassName(status.tone)}`} fill="currentColor" aria-hidden="true" />
                      <div className="browser-extension-row__title min-w-0 truncate text-sm font-medium text-ide-text">{copy.title}</div>
                      <span className={`browser-extension-status inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium ${getStatusClassName(status.tone)}`}>
                        {status.label}
                      </span>
                    </div>
                    <div className="browser-extension-row__description mt-0.5 text-[11px] leading-4 text-ide-muted">
                      {copy.description}
                    </div>
                    <div className="browser-extension-row__facts mt-1.5 flex flex-wrap gap-1.5 text-[11px] text-ide-muted">
                      <span className="browser-extension-meta__pill rounded-full px-2 py-0.5" title={t('browserExtensions.meta.capabilityTitle')}>
                        {copy.capabilityLabel}
                      </span>
                      <span className="browser-extension-meta__pill rounded-full px-2 py-0.5">
                        {t('browserExtensions.meta.runtime', { value: runtimeLabel })}
                      </span>
                    </div>
                    {!item.effectiveEnabled && item.requestedEnabled && !item.policyLocked && (
                      <div className="browser-extension-row__status-copy mt-1.5 text-[11px] leading-4 text-ide-muted">{status.description}</div>
                    )}
                    {item.policyLocked && (
                      <div className="browser-extension-policy-reason mt-1.5 text-[11px] leading-4">{status.description}</div>
                    )}
                  </div>

                  <button
                    type="button"
                    aria-pressed={item.requestedEnabled}
                    aria-label={getToggleTitle(item, copy, t)}
                    onClick={() => void toggleRequestedEnabled(item)}
                    disabled={isToggleDisabled}
                    className={`browser-extension-toggle inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium transition-[filter,transform,background-color,border-color,color] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.98] ${item.policyLocked
                      ? 'browser-extension-toggle--locked'
                      : item.requestedEnabled
                        ? 'browser-extension-toggle--on hover:brightness-105'
                        : 'browser-extension-toggle--off hover:bg-ide-hover/70'
                      } disabled:cursor-not-allowed disabled:opacity-55`}
                    title={getToggleTitle(item, copy, t)}
                  >
                    {item.requestedEnabled ? <ToggleRight size={14} /> : <ToggleLeft size={14} />}
                    {getToggleLabel(item, isBusy, t)}
                  </button>
                </article>
              )
            })}
          </div>
        </>
      )}
    </div>
  )
}

export default memo(BrowserExtensionRegistryPanel)
