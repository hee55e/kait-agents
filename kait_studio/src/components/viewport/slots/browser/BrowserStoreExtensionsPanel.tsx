import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { AlertCircle, ExternalLink, MoreHorizontal, Pin, PinOff, Puzzle, Trash2 } from 'lucide-react'

import useTranslation, { type TranslationKey } from '../../../../locales'

type TranslateFn = (key: TranslationKey, params?: Record<string, string | number>) => string

const tk = (key: string): TranslationKey => key as TranslationKey

export interface StoreExtensionItem {
  id: string
  name: string
  description: string
  version: string
  iconDataUrl: string | null
  manifestVersion: number | null
  enabled: boolean
  pinned: boolean
  optionsUrl: string | null
}

export interface StoreExtensionListResult {
  success: boolean
  profileName?: string
  runtimeReady?: boolean
  extensionsPath?: string
  items?: StoreExtensionItem[]
  error?: string
}

function getBrowserApi(): KaitDesktopAPI['browser'] | null {
  const desktop = window.kaitDesktop as unknown as KaitDesktopAPI | undefined
  return desktop?.browser || null
}

/**
 * Loads the extensions installed from the Chrome Web Store for one profile.
 *
 * The list comes from the main process because the renderer cannot read extension
 * directories, cannot resolve `__MSG_name__` placeholders, and cannot load
 * `chrome-extension://` icons. The main process returns display-ready values.
 */
export function useStoreExtensions(profileName: string, incognito: boolean) {
  const { t } = useTranslation()
  const [items, setItems] = useState<StoreExtensionItem[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [runtimeReady, setRuntimeReady] = useState(false)

  const load = useCallback(async (options?: { silent?: boolean }) => {
    if (incognito) {
      setItems([])
      setError(null)
      setIsLoading(false)
      setRuntimeReady(false)
      return
    }

    const api = getBrowserApi()
    if (!api?.storeExtensions?.list) {
      setItems([])
      setError(t(tk('browserExtensions.store.errors.apiUnavailable')))
      setIsLoading(false)
      return
    }

    // A refresh after a toggle must not flip the list back to a loading skeleton: that
    // unmounts every row and reads as the whole panel flickering. Only the first load,
    // when there is nothing to show yet, is allowed to present the loading state.
    if (!options?.silent) setIsLoading(true)
    setError(null)
    try {
      const result = (await api.storeExtensions.list(profileName)) as StoreExtensionListResult
      if (!result?.success) {
        setItems([])
        setError(result?.error || t(tk('browserExtensions.store.errors.loadFailed')))
        return
      }
      setItems(Array.isArray(result.items) ? result.items : [])
      setRuntimeReady(Boolean(result.runtimeReady))
    } catch (loadError) {
      setItems([])
      setError(loadError instanceof Error ? loadError.message : String(loadError))
    } finally {
      setIsLoading(false)
    }
  }, [incognito, profileName, t])

  const refresh = useCallback(() => load({ silent: true }), [load])

  /**
   * Applies a local change before the main process confirms it, so a toggle or pin moves
   * on the same frame as the click. The caller reverts by refreshing on failure.
   */
  const patchItem = useCallback((extensionId: string, patch: Partial<StoreExtensionItem>) => {
    setItems((current) => current.map((item) => (item.id === extensionId ? { ...item, ...patch } : item)))
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  return { items, isLoading, error, runtimeReady, reload: refresh, patchItem, setError }
}

function ExtensionIcon({ item, size }: { item: StoreExtensionItem; size: number }) {
  if (item.iconDataUrl) {
    return (
      <img
        src={item.iconDataUrl}
        alt=""
        width={size}
        height={size}
        className="browser-store-ext__icon-image shrink-0 rounded-[5px]"
        draggable={false}
      />
    )
  }
  return (
    <span
      className="browser-store-ext__icon-fallback flex shrink-0 items-center justify-center rounded-[5px]"
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      <Puzzle size={Math.max(10, Math.round(size * 0.6))} />
    </span>
  )
}

interface BrowserPinnedExtensionIconsProps {
  items: StoreExtensionItem[]
  onOpenPopup: (extensionId: string, anchor: DOMRect) => void
}

/**
 * Toolbar strip of pinned extensions, matching the Chrome/Edge model: pinning an
 * extension puts its icon next to the puzzle button, and clicking it opens the
 * extension's own popup or fires its click handler.
 */
export const BrowserPinnedExtensionIcons = memo(function BrowserPinnedExtensionIcons({
  items,
  onOpenPopup,
}: BrowserPinnedExtensionIconsProps) {
  const { t } = useTranslation()
  // A pin must be visible even while the extension is switched off. Filtering on
  // `enabled` too made pinning a disabled extension look like the pin did nothing.
  const pinned = items.filter((item) => item.pinned)
  if (pinned.length === 0) return null

  return (
    <>
      {pinned.map((item) => (
        <button
          key={item.id}
          type="button"
          onClick={(event) => {
            if (!item.enabled) return
            onOpenPopup(item.id, event.currentTarget.getBoundingClientRect())
          }}
          aria-disabled={!item.enabled}
          className={`browser-chrome-action-icon--pinned inline-flex h-8 w-8 items-center justify-center rounded-full transition-[background-color,color,transform,opacity] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] ${item.enabled ? 'text-ide-muted hover:bg-ide-hover/75 hover:text-ide-text active:scale-[0.97]' : 'browser-chrome-action-icon--pinned-off cursor-default text-ide-muted'}`}
          title={item.enabled ? item.name : t(tk('browserExtensions.store.pinnedDisabled'), { name: item.name })}
          aria-label={item.name}
          data-testid={`browser-pinned-extension-${item.id}`}
        >
          <ExtensionIcon item={item} size={16} />
        </button>
      ))}
    </>
  )
})

interface BrowserStoreExtensionsPanelProps {
  profileName: string
  incognito: boolean
  items: StoreExtensionItem[]
  isLoading: boolean
  error: string | null
  runtimeReady: boolean
  onReload: () => Promise<void> | void
  onPatchItem: (extensionId: string, patch: Partial<StoreExtensionItem>) => void
  onOpenUrl: (url: string) => void
  onOpenPopup: (extensionId: string, anchor: DOMRect) => void
}

function BrowserStoreExtensionsPanel({
  profileName,
  incognito,
  items,
  isLoading,
  error,
  runtimeReady,
  onReload,
  onPatchItem,
  onOpenUrl,
  onOpenPopup,
}: BrowserStoreExtensionsPanelProps) {
  const { t } = useTranslation()
  const [busyId, setBusyId] = useState<string | null>(null)
  const [openMenuId, setOpenMenuId] = useState<string | null>(null)
  const [confirmRemoveId, setConfirmRemoveId] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const menuContainerRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!openMenuId) return
    const handlePointerDown = (event: MouseEvent) => {
      if (!menuContainerRef.current) return
      if (menuContainerRef.current.contains(event.target as Node)) return
      setOpenMenuId(null)
    }
    document.addEventListener('mousedown', handlePointerDown)
    return () => document.removeEventListener('mousedown', handlePointerDown)
  }, [openMenuId])

  const toggleEnabled = useCallback(
    async (item: StoreExtensionItem) => {
      const api = getBrowserApi()
      if (!api?.storeExtensions?.setEnabled) return
      const nextEnabled = !item.enabled
      setBusyId(item.id)
      setActionError(null)
      // Move the switch on the click frame, then let the main process confirm. A failure
      // re-reads the authoritative state instead of leaving the optimistic value behind.
      onPatchItem(item.id, { enabled: nextEnabled })
      try {
        const result = await api.storeExtensions.setEnabled(profileName, item.id, nextEnabled)
        if (!result?.success) {
          setActionError(result?.error || t(tk('browserExtensions.store.errors.toggleFailed')))
          await onReload()
          return
        }
        await onReload()
      } catch (toggleError) {
        setActionError(toggleError instanceof Error ? toggleError.message : String(toggleError))
        await onReload()
      } finally {
        setBusyId(null)
      }
    },
    [onPatchItem, onReload, profileName, t]
  )

  const togglePinned = useCallback(
    async (item: StoreExtensionItem) => {
      const api = getBrowserApi()
      if (!api?.storeExtensions?.setPinned) return
      const nextPinned = !item.pinned
      setBusyId(item.id)
      setActionError(null)
      onPatchItem(item.id, { pinned: nextPinned })
      try {
        const result = await api.storeExtensions.setPinned(profileName, item.id, nextPinned)
        if (!result?.success) {
          setActionError(result?.error || t(tk('browserExtensions.store.errors.pinFailed')))
          await onReload()
          return
        }
        await onReload()
      } catch (pinError) {
        setActionError(pinError instanceof Error ? pinError.message : String(pinError))
        await onReload()
      } finally {
        setBusyId(null)
      }
    },
    [onPatchItem, onReload, profileName, t]
  )

  const removeExtension = useCallback(
    async (item: StoreExtensionItem) => {
      const api = getBrowserApi()
      if (!api?.storeExtensions?.uninstall) return
      setBusyId(item.id)
      setActionError(null)
      try {
        const result = await api.storeExtensions.uninstall(profileName, item.id)
        if (!result?.success) {
          setActionError(result?.error || t(tk('browserExtensions.store.errors.removeFailed')))
          return
        }
        setConfirmRemoveId(null)
        setOpenMenuId(null)
        await onReload()
      } catch (removeError) {
        setActionError(removeError instanceof Error ? removeError.message : String(removeError))
      } finally {
        setBusyId(null)
      }
    },
    [onReload, profileName, t]
  )

  if (incognito) {
    return (
      <div className="browser-extension-panel browser-extension-panel--notice mx-1 mt-1 rounded-xl border px-3 py-3 text-xs text-ide-muted">
        <div className="flex items-center gap-2">
          <Puzzle size={14} className="browser-extension-muted-icon shrink-0" />
          <span>{t(tk('browserExtensions.incognitoNotice'))}</span>
        </div>
      </div>
    )
  }

  const visibleError = error || actionError

  return (
    <div className="browser-store-ext mx-1 mt-1 rounded-xl border px-2 py-2">
      <div className="flex items-center justify-between gap-2 px-1 pb-1.5">
        <div className="min-w-0">
          <div className="browser-extension-panel__eyebrow text-[10px] font-medium uppercase tracking-[0.14em]">
            {t(tk('browserExtensions.store.sectionTitle'))}
          </div>
          <div className="mt-0.5 text-[11px] leading-4 text-ide-muted">
            {t(tk('browserExtensions.store.sectionHint'))}
          </div>
        </div>
        {!isLoading && items.length > 0 && (
          <span className="browser-extension-meta__pill shrink-0 rounded-full px-2 py-0.5 text-[10px]">
            {t(tk('browserExtensions.store.count'), { count: items.length })}
          </span>
        )}
      </div>

      {isLoading && (
        <div className="browser-extension-loading flex items-center justify-between gap-3 rounded-xl px-2.5 py-2 text-xs text-ide-muted">
          <span>{t(tk('browserExtensions.store.loading'))}</span>
          <span className="browser-extension-loading__pulse" aria-hidden="true" />
        </div>
      )}

      {visibleError && (
        <div className="browser-extension-panel__error mt-1 flex items-start gap-1.5 rounded border px-2 py-1 text-[11px]">
          <AlertCircle size={12} className="mt-0.5 shrink-0" />
          <span>{visibleError}</span>
        </div>
      )}

      {!isLoading && !error && items.length === 0 && (
        <div className="browser-extension-empty rounded-xl px-3 py-5 text-center text-xs text-ide-muted">
          <div className="font-medium text-ide-text">{t(tk('browserExtensions.store.empty.title'))}</div>
          <div className="mt-1">{t(tk('browserExtensions.store.empty.description'))}</div>
        </div>
      )}

      {!isLoading && items.length > 0 && (
        <div className="browser-extension-list overflow-hidden rounded-xl border" role="list">
          {items.map((item) => {
            const isBusy = busyId === item.id
            const isMenuOpen = openMenuId === item.id
            const isConfirming = confirmRemoveId === item.id

            return (
              <article
                key={item.id}
                className={`browser-extension-row browser-store-ext__row px-2 py-2 ${item.enabled ? '' : 'browser-store-ext__row--off'}`}
                role="listitem"
              >
                <div className="flex items-start gap-2">
                  <button
                    type="button"
                    className="browser-store-ext__icon-button mt-0.5 inline-flex shrink-0 items-center justify-center rounded-lg p-0.5"
                    onClick={(event) => {
                      if (!item.enabled) return
                      onOpenPopup(item.id, event.currentTarget.getBoundingClientRect())
                    }}
                    disabled={!item.enabled}
                    title={item.name}
                    aria-label={item.name}
                  >
                    <ExtensionIcon item={item} size={22} />
                  </button>

                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <div className="browser-extension-row__title min-w-0 truncate text-sm font-medium text-ide-text">
                        {item.name}
                      </div>
                      <span className="browser-store-ext__version shrink-0 text-[10px] text-ide-muted">
                        {item.version}
                      </span>
                    </div>
                    {item.description && (
                      <div className="browser-extension-row__description mt-0.5 line-clamp-2 text-[11px] leading-4 text-ide-muted">
                        {item.description}
                      </div>
                    )}
                  </div>

                  <div className="flex shrink-0 items-center gap-1">
                    <button
                      type="button"
                      onClick={() => void togglePinned(item)}
                      disabled={isBusy}
                      aria-pressed={item.pinned}
                      className={`browser-store-ext__pin inline-flex h-6 w-6 items-center justify-center rounded-full transition-[background-color,color,transform] duration-150 active:scale-[0.97] ${item.pinned ? 'browser-store-ext__pin--active' : 'text-ide-muted hover:bg-ide-hover/70'} disabled:cursor-not-allowed disabled:opacity-50`}
                      title={
                        item.pinned
                          ? t(tk('browserExtensions.store.pin.unpin'))
                          : t(tk('browserExtensions.store.pin.pin'))
                      }
                      aria-label={
                        item.pinned
                          ? t(tk('browserExtensions.store.pin.unpin'))
                          : t(tk('browserExtensions.store.pin.pin'))
                      }
                    >
                      {item.pinned ? <Pin size={13} /> : <PinOff size={13} />}
                    </button>

                    <button
                      type="button"
                      role="switch"
                      aria-checked={item.enabled}
                      aria-label={item.name}
                      onClick={() => void toggleEnabled(item)}
                      disabled={isBusy || !runtimeReady}
                      className={`browser-store-ext__switch relative inline-flex h-[18px] w-[32px] shrink-0 items-center rounded-full border transition-[background-color,border-color] duration-150 disabled:cursor-not-allowed disabled:opacity-50 ${item.enabled ? 'browser-store-ext__switch--on' : 'browser-store-ext__switch--off'}`}
                      title={
                        !runtimeReady
                          ? t(tk('browserExtensions.store.runtimeNotReady'))
                          : item.enabled
                            ? t(tk('browserExtensions.actions.turnOff'))
                            : t(tk('browserExtensions.actions.turnOn'))
                      }
                    >
                      <span
                        className={`browser-store-ext__switch-thumb inline-block h-[12px] w-[12px] rounded-full transition-transform duration-150 ${item.enabled ? 'translate-x-[16px]' : 'translate-x-[3px]'}`}
                      />
                    </button>

                    <div className="relative" ref={isMenuOpen ? menuContainerRef : undefined}>
                      <button
                        type="button"
                        onClick={() => setOpenMenuId(isMenuOpen ? null : item.id)}
                        disabled={isBusy}
                        className="browser-store-ext__menu-button inline-flex h-6 w-6 items-center justify-center rounded-full text-ide-muted transition-[background-color,color,transform] duration-150 hover:bg-ide-hover/70 hover:text-ide-text active:scale-[0.97] disabled:cursor-not-allowed disabled:opacity-50"
                        title={t(tk('browserExtensions.store.menu.open'), { name: item.name })}
                        aria-label={t(tk('browserExtensions.store.menu.open'), { name: item.name })}
                        aria-expanded={isMenuOpen}
                      >
                        <MoreHorizontal size={14} />
                      </button>

                      {isMenuOpen && (
                        <div className="browser-popover browser-store-ext__menu absolute right-0 top-full z-30 mt-1 w-[168px] overflow-hidden rounded-xl border p-1">
                          <button
                            type="button"
                            disabled={!item.optionsUrl}
                            onClick={() => {
                              setOpenMenuId(null)
                              if (item.optionsUrl) onOpenUrl(item.optionsUrl)
                            }}
                            className="browser-store-ext__menu-item flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-ide-text transition-colors duration-150 hover:bg-ide-hover/70 disabled:cursor-not-allowed disabled:opacity-50"
                            title={
                              item.optionsUrl
                                ? t(tk('browserExtensions.store.menu.options'))
                                : t(tk('browserExtensions.store.menu.noOptions'))
                            }
                          >
                            <ExternalLink size={12} className="shrink-0" />
                            <span>{t(tk('browserExtensions.store.menu.options'))}</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setOpenMenuId(null)
                              setConfirmRemoveId(item.id)
                            }}
                            className="browser-store-ext__menu-item browser-chrome-menu-danger flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition-colors duration-150"
                          >
                            <Trash2 size={12} className="shrink-0" />
                            <span>{t(tk('browserExtensions.store.menu.remove'))}</span>
                          </button>
                        </div>
                      )}
                    </div>
                  </div>
                </div>

                {isConfirming && (
                  <div className="browser-store-ext__confirm mt-2 rounded-lg border px-2 py-2">
                    <div className="text-[11px] font-medium text-ide-text">
                      {t(tk('browserExtensions.store.confirmRemove.title'), { name: item.name })}
                    </div>
                    <div className="mt-0.5 text-[11px] leading-4 text-ide-muted">
                      {t(tk('browserExtensions.store.confirmRemove.description'))}
                    </div>
                    <div className="mt-1.5 flex items-center justify-end gap-1.5">
                      <button
                        type="button"
                        onClick={() => setConfirmRemoveId(null)}
                        disabled={isBusy}
                        className="browser-chrome-primary-button rounded-full px-2.5 py-1 text-[11px] disabled:opacity-50"
                      >
                        {t(tk('browserExtensions.store.confirmRemove.cancel'))}
                      </button>
                      <button
                        type="button"
                        onClick={() => void removeExtension(item)}
                        disabled={isBusy}
                        className="browser-chrome-menu-danger rounded-full border px-2.5 py-1 text-[11px] disabled:opacity-50"
                      >
                        {t(tk('browserExtensions.store.confirmRemove.confirm'))}
                      </button>
                    </div>
                  </div>
                )}
              </article>
            )
          })}
        </div>
      )}

      <div className="mt-2 px-1">
        <button
          type="button"
          onClick={() => onOpenUrl('https://chromewebstore.google.com/')}
          className="browser-store-ext__store-link inline-flex w-full items-center justify-center gap-1.5 rounded-lg px-2 py-1.5 text-[11px] text-ide-muted transition-colors duration-150 hover:bg-ide-hover/70 hover:text-ide-text"
        >
          <ExternalLink size={12} />
          <span>{t(tk('browserExtensions.store.footer.openStore'))}</span>
        </button>
      </div>
    </div>
  )
}

export default memo(BrowserStoreExtensionsPanel)
