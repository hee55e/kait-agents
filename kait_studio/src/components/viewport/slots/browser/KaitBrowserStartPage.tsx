import { useEffect, useMemo, useState, type FormEvent } from 'react'

import useTranslation from '../../../../locales'

import { KAIT_BROWSER_EXTENSION_MARKET_URL, KAIT_BROWSER_HOME_DISPLAY_URL } from './browserDefaults'

interface KaitBrowserStartPageProps {
  profileName: string
  incognito: boolean
  onNavigate: (url: string) => void
}

interface ShortcutDefinition {
  id: string
  label: string
  url: string
  monogram: string
  host: string
  faviconUrl?: string | null
}

interface StartBookmarkItem {
  id: string
  type: 'bookmark'
  title: string
  url: string
  faviconUrl?: string | null
}

interface StartBookmarkFolder {
  id: string
  type: 'folder'
  title: string
  children?: StartBookmarkNode[]
}

type StartBookmarkNode = StartBookmarkItem | StartBookmarkFolder

interface StartBookmarkState {
  root?: StartBookmarkFolder
}

interface StartBookmarkListResult {
  success?: boolean
  state?: unknown
}

interface StartBookmarkApi {
  listBookmarks?: (profileName: string) => Promise<StartBookmarkListResult>
}

const TOOLBAR_FOLDER_ID = 'toolbar'

const DEFAULT_SHORTCUTS: ShortcutDefinition[] = [
  { id: 'google', label: 'Google', url: 'https://www.google.com', monogram: 'G', host: 'google.com' },
  { id: 'chatgpt', label: 'ChatGPT', url: 'https://chatgpt.com', monogram: 'C', host: 'chatgpt.com' },
  { id: 'youtube', label: 'YouTube', url: 'https://www.youtube.com', monogram: 'Y', host: 'youtube.com' },
  { id: 'openai', label: 'OpenAI', url: 'https://openai.com', monogram: 'O', host: 'openai.com' },
  { id: 'kling', label: 'Kling', url: 'https://klingai.com', monogram: 'K', host: 'klingai.com' },
  { id: 'dribbble', label: 'Dribbble', url: 'https://dribbble.com', monogram: 'D', host: 'dribbble.com' },
  { id: 'github', label: 'GitHub', url: 'https://github.com', monogram: 'Gh', host: 'github.com' },
  { id: 'pinterest', label: 'Pinterest', url: 'https://www.pinterest.com', monogram: 'P', host: 'pinterest.com' },
]

function getHostname(value: string): string {
  try {
    return new URL(value).hostname.replace(/^www\./, '')
  } catch {
    return value.replace(/^https?:\/\//, '').split('/')[0] || value
  }
}

function getMonogram(label: string): string {
  const cleaned = label.trim()
  if (!cleaned) return '•'
  const words = cleaned.split(/\s+/).filter(Boolean)
  if (words.length > 1) return words.slice(0, 2).map((word) => word[0]).join('').toUpperCase()
  return cleaned.slice(0, 2).toUpperCase()
}

function getDesktopBookmarkApi(): StartBookmarkApi | null {
  const candidate = (window as typeof window & { kaitDesktop?: { browser?: StartBookmarkApi } }).kaitDesktop?.browser
  return candidate?.listBookmarks ? candidate : null
}

function isBookmarkItem(value: unknown): value is StartBookmarkItem {
  const candidate = value as Partial<StartBookmarkItem>
  return candidate?.type === 'bookmark' && typeof candidate.url === 'string' && typeof candidate.title === 'string'
}

function isBookmarkFolder(value: unknown): value is StartBookmarkFolder {
  const candidate = value as Partial<StartBookmarkFolder>
  return candidate?.type === 'folder' && typeof candidate.title === 'string'
}

function findToolbarFolder(root: StartBookmarkFolder | undefined): StartBookmarkFolder | null {
  if (!root?.children?.length) return null
  const toolbar = root.children.find((child) => isBookmarkFolder(child) && child.id === TOOLBAR_FOLDER_ID)
  return isBookmarkFolder(toolbar) ? toolbar : null
}

function flattenBookmarkItems(nodes: StartBookmarkNode[] = [], limit = 12): StartBookmarkItem[] {
  const items: StartBookmarkItem[] = []
  const visit = (node: StartBookmarkNode) => {
    if (items.length >= limit) return
    if (isBookmarkItem(node)) {
      items.push(node)
      return
    }
    if (isBookmarkFolder(node)) {
      node.children?.forEach(visit)
    }
  }
  nodes.forEach(visit)
  return items
}

function coerceShortcutsFromBookmarkState(state: unknown): ShortcutDefinition[] {
  const root = (state as StartBookmarkState | undefined)?.root
  if (!isBookmarkFolder(root)) return []
  const toolbar = findToolbarFolder(root)
  const sourceItems = flattenBookmarkItems(toolbar?.children || root.children || [], 12)
  return sourceItems.map((item) => {
    const host = getHostname(item.url)
    return {
      id: item.id,
      label: item.title || host,
      url: item.url,
      monogram: getMonogram(item.title || host),
      host,
      faviconUrl: item.faviconUrl || null,
    }
  })
}

function resolveFaviconCandidates(url: string, faviconUrl?: string | null): string[] {
  const candidates: string[] = []
  const normalizedFaviconUrl = typeof faviconUrl === 'string' && faviconUrl.trim() ? faviconUrl.trim() : ''
  if (normalizedFaviconUrl) candidates.push(normalizedFaviconUrl)

  try {
    const parsed = new URL(url)
    const googleFavicon = `https://www.google.com/s2/favicons?domain=${parsed.hostname}&sz=64`
    const originFavicon = `${parsed.origin}/favicon.ico`
    if (!candidates.includes(googleFavicon)) candidates.push(googleFavicon)
    if (!candidates.includes(originFavicon)) candidates.push(originFavicon)
  } catch {
    return candidates
  }

  return candidates
}

function SearchIcon({ className = '' }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false" className={className}>
      <path d="m20 20-4.4-4.4M10.9 17.2a6.3 6.3 0 1 1 0-12.6 6.3 6.3 0 0 1 0 12.6Z" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
    </svg>
  )
}

function ArrowIcon({ className = '' }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false" className={className}>
      <path d="M7 17 17 7m0 0H9.4M17 7v7.6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function ShieldIcon({ className = '' }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false" className={className}>
      <path d="M12 3.7 18.2 6v4.7c0 4-2.45 7.2-6.2 9.05-3.75-1.85-6.2-5.05-6.2-9.05V6L12 3.7Z" stroke="currentColor" strokeWidth="1.55" strokeLinejoin="round" />
      <path d="m9.2 12.1 1.85 1.85 3.9-4.15" stroke="currentColor" strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function PuzzleIcon({ className = '' }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false" className={className}>
      <path
        d="M9.4 4.6a1.9 1.9 0 0 1 3.8 0v.9h2.1c.66 0 1.2.54 1.2 1.2v2.1h.9a1.9 1.9 0 0 1 0 3.8h-.9v2.1c0 .66-.54 1.2-1.2 1.2h-2.1v.9a1.9 1.9 0 0 1-3.8 0v-.9H7.3c-.66 0-1.2-.54-1.2-1.2v-2.1h-.9a1.9 1.9 0 0 1 0-3.8h.9V6.7c0-.66.54-1.2 1.2-1.2h2.1v-.9Z"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinejoin="round"
      />
    </svg>
  )
}


function StartPageBot({ tone, className = '' }: { tone: 'primary' | 'signal'; className?: string }) {
  return (
    <span
      className={`browser-start-bot browser-start-bot--${tone} ${className}`}
      aria-hidden="true"
    >
      <span className="browser-start-bot__eye browser-start-bot__eye--first" />
      <span className="browser-start-bot__eye browser-start-bot__eye--second" />
    </span>
  )
}

function StartPageBackdrop() {
  return (
    <div className="pointer-events-none absolute inset-0 overflow-hidden [contain:paint]" aria-hidden="true">
      <div className="browser-start-backdrop__wash" />
      <svg className="browser-start-backdrop__circuit absolute inset-x-0 top-0 h-full w-full" viewBox="0 0 1200 720" fill="none" preserveAspectRatio="none">
        <path d="M600 26h208c24 0 34 10 34 34v76c0 22 10 32 32 32h224" stroke="currentColor" strokeWidth="1" />
        <path d="M74 590h248c22 0 34-12 34-34v-58c0-22 11-34 34-34h158" stroke="currentColor" strokeWidth="1" />
        <circle cx="842" cy="136" r="4" fill="currentColor" />
        <circle cx="356" cy="556" r="4" fill="currentColor" />
      </svg>
    </div>
  )
}

function ShortcutFavicon({ shortcut }: { shortcut: ShortcutDefinition }) {
  const candidates = useMemo(() => resolveFaviconCandidates(shortcut.url, shortcut.faviconUrl), [shortcut.faviconUrl, shortcut.url])
  const [candidateIndex, setCandidateIndex] = useState(0)
  const src = candidates[candidateIndex] || null

  if (src) {
    return (
      <img
        src={src}
        alt=""
        aria-hidden="true"
        className="h-7 w-7 object-contain"
        loading="lazy"
        decoding="async"
        draggable={false}
        referrerPolicy="no-referrer"
        onError={() => setCandidateIndex((current) => current + 1)}
      />
    )
  }

  return <span className="text-sm font-bold tracking-[-0.04em]">{shortcut.monogram}</span>
}

function ShortcutButton({
  shortcut,
  onNavigate,
  openLabel,
}: {
  shortcut: ShortcutDefinition
  onNavigate: (url: string) => void
  openLabel: string
}) {
  return (
    <button
      type="button"
      onClick={() => onNavigate(shortcut.url)}
      className="browser-start-shortcut group min-w-0 rounded-[1.15rem] p-1 text-center transition-[transform,background-color] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] hover:-translate-y-0.5 active:translate-y-0"
      aria-label={openLabel}
    >
      <span className="browser-start-shortcut-card flex min-h-[76px] items-center gap-3 rounded-[1rem] px-3 py-2.5 text-left">
        <span className="browser-start-shortcut-icon flex h-10 w-10 shrink-0 items-center justify-center rounded-[0.85rem]">
          <ShortcutFavicon shortcut={shortcut} />
        </span>
        <span className="min-w-0">
          <span className="browser-start-shortcut-label block truncate text-[12px] font-semibold tracking-[-0.01em]">
            {shortcut.label}
          </span>
          <span className="browser-start-shortcut-host mt-0.5 block truncate text-[10px]">
            {shortcut.host}
          </span>
        </span>
      </span>
    </button>
  )
}

function KaitBrowserStartPage({ profileName, incognito, onNavigate }: KaitBrowserStartPageProps) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const [bookmarkShortcuts, setBookmarkShortcuts] = useState<ShortcutDefinition[]>([])

  useEffect(() => {
    let disposed = false
    const api = getDesktopBookmarkApi()
    if (!api || incognito) {
      setBookmarkShortcuts([])
      return () => {
        disposed = true
      }
    }

    api.listBookmarks?.(profileName)
      .then((result) => {
        if (disposed || !result?.success) return
        setBookmarkShortcuts(coerceShortcutsFromBookmarkState(result.state))
      })
      .catch(() => {
        if (!disposed) setBookmarkShortcuts([])
      })

    return () => {
      disposed = true
    }
  }, [incognito, profileName])

  const shortcuts = bookmarkShortcuts.length ? bookmarkShortcuts : DEFAULT_SHORTCUTS
  const visibleShortcuts = shortcuts.slice(0, 8)
  const profileLabel = incognito
    ? t('browserStartPage.profile.private')
    : t('browserStartPage.profile.named', { name: profileName })

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const nextQuery = query.trim()
    if (!nextQuery) return
    onNavigate(nextQuery)
  }

  return (
    <div className="browser-start-page absolute inset-0 overflow-y-auto">
      <StartPageBackdrop />

      <div className="relative mx-auto flex min-h-full w-full max-w-[1040px] flex-col px-5 py-5 sm:px-7 lg:px-9">
        <header className="browser-start-header flex shrink-0 flex-wrap items-center justify-between gap-3 text-[11px]">
          <div className="flex min-w-0 items-center">
            <span className="browser-start-kait-url truncate font-medium uppercase tracking-[0.22em]">
              {KAIT_BROWSER_HOME_DISPLAY_URL}
            </span>
          </div>

          <div className="browser-start-profile flex items-center gap-2 rounded-full px-3 py-1.5">
            <ShieldIcon className="browser-start-profile__icon h-3.5 w-3.5 rounded-full" />
            <span>{profileLabel}</span>
          </div>
        </header>

        <main className="flex min-h-0 flex-1 flex-col justify-center py-6 sm:py-7">
          <section className="mx-auto w-full max-w-[880px]">
            <div className="browser-start-hero text-center">
              <div className="mb-4 flex justify-center">
                <span className="browser-start-badge rounded-full px-3 py-1.5 text-[11px] font-semibold tracking-[0.04em]">
                  <span className="sr-only">{t('browserStartPage.badge.a11y')}</span>
                  <span aria-hidden="true">{t('browserStartPage.badge.visible')}</span>
                </span>
              </div>
              <h1 className="browser-start-title mx-auto max-w-[680px] text-[clamp(2.2rem,4.2vw,3.55rem)] font-bold leading-[0.98] tracking-[-0.065em]">
                {t('browserStartPage.title')}
              </h1>
              <p className="browser-start-description mx-auto mt-3 max-w-[560px] text-[13px] leading-6 sm:text-[14px]">
                {t('browserStartPage.description')}
              </p>
            </div>

            <div className="browser-start-search-stage relative mx-auto mt-7 max-w-[720px]">
              <StartPageBot tone="primary" className="browser-start-bot--left" />
              <StartPageBot tone="signal" className="browser-start-bot--right" />
              <form
                onSubmit={handleSubmit}
                className="browser-start-search relative rounded-[1.65rem] p-1.5"
              >
              <label htmlFor="kait-browser-start-query" className="sr-only">
                {t('browserStartPage.search.label')}
              </label>
              <div className="browser-start-search__field flex items-center gap-2 rounded-[1.58rem] p-2">
                <div className="browser-start-search__icon flex h-10 w-10 shrink-0 items-center justify-center rounded-full">
                  <SearchIcon className="h-5 w-5" />
                </div>
                <input
                  id="kait-browser-start-query"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={t('browserStartPage.search.placeholder')}
                  autoComplete="off"
                  spellCheck={false}
                  className="browser-start-search__input min-w-0 flex-1 bg-transparent px-1 text-[16px] font-medium outline-none focus-visible:outline-none"
                />
                <button
                  type="submit"
                  className="browser-start-search__submit group inline-flex h-10 shrink-0 items-center gap-2 rounded-full py-1 pl-4 pr-1 text-sm font-semibold transition-[transform,background-color] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] active:scale-[0.98]"
                >
                  {t('browserStartPage.search.submit')}
                  <span className="browser-start-search__submit-icon flex h-8 w-8 items-center justify-center rounded-full transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] group-hover:translate-x-0.5 group-hover:-translate-y-px">
                    <ArrowIcon className="h-4 w-4" />
                  </span>
                </button>
              </div>
              </form>
            </div>

            <section className="mx-auto mt-7 max-w-[880px]" aria-labelledby="kait-pinned-shortcuts-title">
              <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
                <div>
                  <h2 id="kait-pinned-shortcuts-title" className="browser-start-shortcuts-title text-[14px] font-semibold tracking-[-0.02em]">
                    {t('browserStartPage.shortcuts.title')}
                  </h2>
                  <p className="browser-start-shortcuts-copy mt-0.5 text-[11px]">
                    {bookmarkShortcuts.length ? t('browserStartPage.shortcuts.loaded') : t('browserStartPage.shortcuts.default')}
                  </p>
                </div>
                <span className="browser-start-shortcut-count rounded-full px-2.5 py-1 text-[11px] font-medium">
                  {t('browserStartPage.shortcuts.count', { count: visibleShortcuts.length })}
                </span>
              </div>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                {visibleShortcuts.map((shortcut) => (
                  <ShortcutButton
                    key={`${shortcut.id}:${shortcut.url}`}
                    shortcut={shortcut}
                    onNavigate={onNavigate}
                    openLabel={t('browserStartPage.shortcuts.openShortcut', { label: shortcut.label })}
                  />
                ))}
              </div>
            </section>

            {/* Store entry point: extensions install into this account's profile. */}
            <section className="mx-auto mt-5 max-w-[880px]" aria-labelledby="kait-extensions-title">
              <button
                type="button"
                onClick={() => onNavigate(KAIT_BROWSER_EXTENSION_MARKET_URL)}
                aria-label={t('browserStartPage.extensions.a11y')}
                data-testid="browser-start-marketplace-entry"
                className="browser-start-market group flex w-full items-center gap-3 rounded-[1.15rem] p-3 text-left transition-[transform,background-color] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] hover:-translate-y-0.5 active:translate-y-0"
              >
                <span className="browser-start-market__icon flex h-10 w-10 shrink-0 items-center justify-center rounded-[0.85rem]">
                  <PuzzleIcon className="h-5 w-5" />
                </span>
                <span className="min-w-0 flex-1">
                  <span id="kait-extensions-title" className="block text-[13px] font-semibold tracking-[-0.01em]">
                    {t('browserStartPage.extensions.title')}
                  </span>
                  <span className="browser-start-market__copy mt-0.5 block text-[11px] leading-5">
                    {t('browserStartPage.extensions.description')}
                  </span>
                </span>
                <span className="browser-start-market__action inline-flex shrink-0 items-center gap-1.5 rounded-full px-3 py-1.5 text-[12px] font-semibold">
                  {t('browserStartPage.extensions.open')}
                  <ArrowIcon className="h-3.5 w-3.5" />
                </span>
              </button>
            </section>
          </section>
        </main>
      </div>
    </div>
  )
}

export default KaitBrowserStartPage
