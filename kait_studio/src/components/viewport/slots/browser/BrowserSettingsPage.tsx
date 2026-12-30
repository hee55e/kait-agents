import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Download,
  ExternalLink,
  History,
  Info,
  Lock,
  Puzzle,
  Search,
  Shield,
  Trash2,
  User,
  X,
} from 'lucide-react'

import BrowserStoreExtensionsPanel, { useStoreExtensions } from './BrowserStoreExtensionsPanel'

/**
 * Edge/Chrome-style settings page.
 *
 * Edge puts its settings behind `edge://settings`: a full page with a left sidebar, a
 * search box, and sections. Electron ships no `chrome://settings`, so this surface is
 * ours to draw. It is deliberately a page and not a modal — the compact modal stays
 * available for quick actions, but this is the complete surface.
 *
 * Only sections backed by a real runtime contract are listed. A section that cannot
 * read or write anything would be decoration, so it is omitted rather than faked.
 */
type SectionId = 'profile' | 'privacy' | 'history' | 'downloads' | 'permissions' | 'extensions' | 'about'

interface BrowserSettingsPageProps {
  profileName: string
  incognito: boolean
  onClose: () => void
  onNavigate: (url: string) => void
  onOpenExtensionPopup: (extensionId: string, anchor: DOMRect) => void
}

interface HistoryEntry {
  id: string
  url: string
  title: string
  visitedAt: string
  visitCount: number
}

interface DownloadEntry {
  id: string
  filename: string
  url: string
  savePath: string
  state: 'progressing' | 'completed' | 'cancelled' | 'interrupted'
  receivedBytes: number
  totalBytes: number
  startedAt: string
}

interface PermissionCatalogItem {
  id: string
  label: string
  description: string
}

type PermissionDecision = 'ask' | 'allow' | 'block'

interface AccountProfile {
  accountId: string | null
  profileName: string
  displayName: string | null
  avatarUrl: string | null
}

const CONTENT_BLOCKING_EXTENSION_ID = 'content_blocking'

const HISTORY_RANGES = [
  { id: 'hour', label: '지난 1시간', hours: 1 },
  { id: 'day', label: '지난 24시간', hours: 24 },
  { id: 'week', label: '지난 7일', hours: 24 * 7 },
  { id: 'month', label: '지난 4주', hours: 24 * 28 },
  { id: 'all', label: '전체 기간', hours: null },
] as const

type HistoryRangeId = (typeof HISTORY_RANGES)[number]['id']

const DATA_TYPE_OPTIONS = [
  { id: 'history', label: '방문 기록', hint: '방문한 페이지 목록' },
  { id: 'cookies', label: '쿠키 및 기타 사이트 데이터', hint: '사이트에서 로그아웃됩니다' },
  { id: 'cache', label: '캐시된 이미지 및 파일', hint: '디스크 공간을 확보합니다' },
  { id: 'siteData', label: '사이트 저장소', hint: '로컬 저장소, IndexedDB, 서비스 워커' },
  { id: 'downloads', label: '다운로드 기록', hint: '목록만 지우고 파일은 유지합니다' },
] as const

type DataTypeId = (typeof DATA_TYPE_OPTIONS)[number]['id']

const DECISION_OPTIONS: Array<{ id: PermissionDecision; label: string }> = [
  { id: 'ask', label: '확인' },
  { id: 'allow', label: '허용' },
  { id: 'block', label: '차단' },
]

const SECTIONS: Array<{ id: SectionId; label: string; icon: typeof User; keywords: string[] }> = [
  { id: 'profile', label: '프로필', icon: User, keywords: ['계정', 'account', 'profile', '로그인'] },
  { id: 'privacy', label: '개인 정보, 검색 및 서비스', icon: Shield, keywords: ['광고', '차단', '쿠키', '캐시', '삭제', 'privacy', 'blocking'] },
  { id: 'history', label: '기록', icon: History, keywords: ['방문', 'history', '기록'] },
  { id: 'downloads', label: '다운로드', icon: Download, keywords: ['파일', 'download', '저장'] },
  { id: 'permissions', label: '사이트 권한', icon: Lock, keywords: ['카메라', '마이크', '알림', '권한', 'permission'] },
  { id: 'extensions', label: '확장 프로그램', icon: Puzzle, keywords: ['확장', 'extension', '스토어', '핀'] },
  { id: 'about', label: '정보', icon: Info, keywords: ['버전', 'about', 'version'] },
]

function getBrowserApi(): KaitDesktopAPI['browser'] | null {
  const desktop = window.kaitDesktop as unknown as KaitDesktopAPI | undefined
  return desktop?.browser || null
}

function formatBytes(value: number) {
  if (!Number.isFinite(value) || value <= 0) return ''
  const units = ['B', 'KB', 'MB', 'GB']
  let size = value
  let unitIndex = 0
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024
    unitIndex += 1
  }
  return `${size >= 10 || unitIndex === 0 ? Math.round(size) : size.toFixed(1)} ${units[unitIndex]}`
}

function hostnameOf(url: string) {
  try {
    return new URL(url).hostname
  } catch {
    return url
  }
}

function startOfDay(date: Date) {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
}

function groupLabel(isoValue: string) {
  const parsed = Date.parse(isoValue)
  if (Number.isNaN(parsed)) return '이전'
  const today = startOfDay(new Date())
  const day = startOfDay(new Date(parsed))
  const dayDiff = Math.round((today - day) / (24 * 60 * 60 * 1000))
  if (dayDiff <= 0) return '오늘'
  if (dayDiff === 1) return '어제'
  if (dayDiff < 7) return '이번 주'
  return new Date(parsed).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' })
}

function formatTime(isoValue: string) {
  const parsed = Date.parse(isoValue)
  if (Number.isNaN(parsed)) return ''
  return new Date(parsed).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

function BrowserSettingsPage({
  profileName,
  incognito,
  onClose,
  onNavigate,
  onOpenExtensionPopup,
}: BrowserSettingsPageProps) {
  const [activeSection, setActiveSection] = useState<SectionId>('profile')
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  const [account, setAccount] = useState<AccountProfile | null>(null)
  const [versions, setVersions] = useState<{ chrome?: string; electron?: string; node?: string }>({})

  const [contentBlockingEnabled, setContentBlockingEnabled] = useState(false)
  const [contentBlockingKnown, setContentBlockingKnown] = useState(false)

  const [historyEntries, setHistoryEntries] = useState<HistoryEntry[]>([])
  const [historyTotal, setHistoryTotal] = useState(0)
  const [historyQuery, setHistoryQuery] = useState('')
  const [historyRange, setHistoryRange] = useState<HistoryRangeId>('day')
  const [historyLoading, setHistoryLoading] = useState(false)

  const [downloads, setDownloads] = useState<DownloadEntry[]>([])
  const [downloadsLoading, setDownloadsLoading] = useState(false)

  const [dataTypes, setDataTypes] = useState<Record<DataTypeId, boolean>>({
    history: true,
    cookies: true,
    cache: true,
    siteData: false,
    downloads: false,
  })
  const [dataRange, setDataRange] = useState<HistoryRangeId>('all')

  const [permissionCatalog, setPermissionCatalog] = useState<PermissionCatalogItem[]>([])
  const [permissionDefaults, setPermissionDefaults] = useState<Record<string, PermissionDecision>>({})
  const [permissionSites, setPermissionSites] = useState<Record<string, Record<string, PermissionDecision>>>({})

  const storeExtensions = useStoreExtensions(profileName, incognito)

  const loadAccount = useCallback(async () => {
    const api = getBrowserApi()
    if (!api?.getAccountProfile) return
    try {
      const result = await api.getAccountProfile()
      if (result) setAccount(result as AccountProfile)
    } catch {
      setAccount(null)
    }
  }, [])

  const loadContentBlocking = useCallback(async () => {
    const api = getBrowserApi()
    if (!api?.extensions?.list) return
    try {
      const result = await api.extensions.list(profileName)
      if (!result?.success) return
      const items = (result.state as { items?: Array<{ id: string; effectiveEnabled?: boolean }> })?.items
      const entry = Array.isArray(items)
        ? items.find((item) => item.id === CONTENT_BLOCKING_EXTENSION_ID)
        : null
      setContentBlockingEnabled(Boolean(entry?.effectiveEnabled))
      setContentBlockingKnown(true)
    } catch {
      setContentBlockingKnown(false)
    }
  }, [profileName])

  const loadHistory = useCallback(
    async (search: string) => {
      const api = getBrowserApi()
      if (!api?.history?.list) return
      setHistoryLoading(true)
      try {
        const result = await api.history.list(profileName, { query: search, limit: 500 })
        if (result?.success) {
          setHistoryEntries(Array.isArray(result.entries) ? (result.entries as HistoryEntry[]) : [])
          setHistoryTotal(Number(result.total) || 0)
        }
      } catch {
        setNotice('방문 기록을 불러오지 못했습니다.')
      } finally {
        setHistoryLoading(false)
      }
    },
    [profileName]
  )

  const loadDownloads = useCallback(async () => {
    const api = getBrowserApi()
    if (!api?.downloads?.list) return
    setDownloadsLoading(true)
    try {
      const result = await api.downloads.list(profileName)
      if (result?.success) {
        setDownloads(Array.isArray(result.entries) ? (result.entries as DownloadEntry[]) : [])
      }
    } catch {
      setNotice('다운로드 목록을 불러오지 못했습니다.')
    } finally {
      setDownloadsLoading(false)
    }
  }, [profileName])

  const loadPermissions = useCallback(async () => {
    const api = getBrowserApi()
    if (!api?.permissions?.getState) return
    try {
      const result = await api.permissions.getState(profileName)
      if (result?.success) {
        setPermissionCatalog(Array.isArray(result.catalog) ? (result.catalog as PermissionCatalogItem[]) : [])
        setPermissionDefaults((result.defaults || {}) as Record<string, PermissionDecision>)
        setPermissionSites((result.sites || {}) as Record<string, Record<string, PermissionDecision>>)
      }
    } catch {
      setNotice('사이트 권한을 불러오지 못했습니다.')
    }
  }, [profileName])

  useEffect(() => {
    const desktop = window.kaitDesktop as unknown as { versions?: { chrome?: string; electron?: string; node?: string } } | undefined
    if (desktop?.versions) setVersions(desktop.versions)
    void loadAccount()
    void loadContentBlocking()
    void loadPermissions()
  }, [loadAccount, loadContentBlocking, loadPermissions])

  useEffect(() => {
    if (activeSection !== 'history') return
    const timeoutId = window.setTimeout(() => {
      void loadHistory(historyQuery)
    }, 200)
    return () => window.clearTimeout(timeoutId)
  }, [activeSection, historyQuery, loadHistory])

  useEffect(() => {
    if (activeSection !== 'downloads') return
    void loadDownloads()
  }, [activeSection, loadDownloads])

  const toggleContentBlocking = async () => {
    const api = getBrowserApi()
    if (!api?.extensions?.update) return
    const next = !contentBlockingEnabled
    setBusy(true)
    try {
      const result = await api.extensions.update(profileName, CONTENT_BLOCKING_EXTENSION_ID, {
        requestedEnabled: next,
      })
      if (result?.success) {
        setContentBlockingEnabled(next)
        setNotice(next ? '콘텐츠 차단을 켰습니다.' : '콘텐츠 차단을 껐습니다.')
      } else {
        setNotice(result?.error || '콘텐츠 차단 상태를 바꾸지 못했습니다.')
      }
    } catch {
      setNotice('콘텐츠 차단 상태를 바꾸지 못했습니다.')
    } finally {
      setBusy(false)
    }
  }

  const deleteHistoryRange = async () => {
    const api = getBrowserApi()
    if (!api?.history) return
    const range = HISTORY_RANGES.find((item) => item.id === historyRange)
    setBusy(true)
    try {
      const result =
        range && range.hours === null
          ? await api.history.clear(profileName)
          : await api.history.deleteRange(profileName, {
              sinceIso: new Date(Date.now() - (range?.hours || 24) * 60 * 60 * 1000).toISOString(),
            })
      if (result?.success) {
        setNotice(`${Number(result.removed) || 0}건의 기록을 삭제했습니다.`)
        await loadHistory(historyQuery)
      } else {
        setNotice(result?.error || '기록을 삭제하지 못했습니다.')
      }
    } catch {
      setNotice('기록을 삭제하지 못했습니다.')
    } finally {
      setBusy(false)
    }
  }

  const deleteHistoryEntry = async (entryId: string) => {
    const api = getBrowserApi()
    if (!api?.history) return
    try {
      const result = await api.history.deleteEntry(profileName, entryId)
      if (result?.success) {
        setHistoryEntries((current) => current.filter((entry) => entry.id !== entryId))
        setHistoryTotal((current) => Math.max(0, current - 1))
      }
    } catch {
      setNotice('해당 기록을 삭제하지 못했습니다.')
    }
  }

  const clearBrowsingData = async () => {
    const api = getBrowserApi()
    if (!api?.data?.clear) return
    const selected = DATA_TYPE_OPTIONS.filter((option) => dataTypes[option.id]).map((option) => option.id)
    if (selected.length === 0) {
      setNotice('삭제할 항목을 하나 이상 선택하세요.')
      return
    }
    const range = HISTORY_RANGES.find((item) => item.id === dataRange)
    setBusy(true)
    try {
      const result = await api.data.clear(profileName, {
        dataTypes: selected,
        sinceIso:
          range && range.hours !== null
            ? new Date(Date.now() - range.hours * 60 * 60 * 1000).toISOString()
            : undefined,
      })
      if (result?.success) {
        setNotice('인터넷 사용 기록을 삭제했습니다.')
        await loadHistory(historyQuery)
        await loadDownloads()
      } else {
        const failed = Object.entries(result?.results || {})
          .filter(([, value]) => !value?.success)
          .map(([key]) => key)
        setNotice(failed.length > 0 ? `삭제하지 못한 항목: ${failed.join(', ')}` : result?.error || '삭제하지 못했습니다.')
      }
    } catch {
      setNotice('인터넷 사용 기록을 삭제하지 못했습니다.')
    } finally {
      setBusy(false)
    }
  }

  const setDefaultDecision = async (permissionId: string, decision: PermissionDecision) => {
    const api = getBrowserApi()
    if (!api?.permissions) return
    try {
      const result = await api.permissions.setDefault(profileName, permissionId, decision)
      if (result?.success && result.defaults) {
        setPermissionDefaults(result.defaults as Record<string, PermissionDecision>)
      }
    } catch {
      setNotice('권한 기본값을 변경하지 못했습니다.')
    }
  }

  const clearSitePermission = async (origin: string) => {
    const api = getBrowserApi()
    if (!api?.permissions) return
    try {
      const result = await api.permissions.clearSite(profileName, origin)
      if (result?.success && result.sites) {
        setPermissionSites(result.sites as Record<string, Record<string, PermissionDecision>>)
      }
    } catch {
      setNotice('해당 사이트 권한을 초기화하지 못했습니다.')
    }
  }

  const openDownload = async (downloadId: string) => {
    const api = getBrowserApi()
    if (!api?.downloads) return
    const result = await api.downloads.open(profileName, downloadId)
    if (!result?.success) setNotice(result?.error || '파일을 열지 못했습니다.')
  }

  const revealDownload = async (downloadId: string) => {
    const api = getBrowserApi()
    if (!api?.downloads) return
    const result = await api.downloads.reveal(profileName, downloadId)
    if (!result?.success) setNotice(result?.error || '폴더를 열지 못했습니다.')
  }

  const clearDownloads = async () => {
    const api = getBrowserApi()
    if (!api?.downloads) return
    setBusy(true)
    try {
      const result = await api.downloads.clear(profileName)
      if (result?.success) {
        setDownloads([])
        setNotice('다운로드 목록을 지웠습니다. 디스크의 파일은 유지됩니다.')
      }
    } catch {
      setNotice('다운로드 목록을 지우지 못했습니다.')
    } finally {
      setBusy(false)
    }
  }

  // Search narrows the sidebar the way Edge does: a section is offered when its own
  // label or one of its keywords matches.
  const visibleSections = useMemo(() => {
    const needle = query.trim().toLowerCase()
    if (!needle) return SECTIONS
    return SECTIONS.filter((section) => {
      if (section.label.toLowerCase().includes(needle)) return true
      return section.keywords.some((keyword) => keyword.toLowerCase().includes(needle))
    })
  }, [query])

  useEffect(() => {
    if (visibleSections.length === 0) return
    if (visibleSections.some((section) => section.id === activeSection)) return
    setActiveSection(visibleSections[0].id)
  }, [visibleSections, activeSection])

  const groupedHistory = historyEntries.reduce<Record<string, HistoryEntry[]>>((groups, entry) => {
    const label = groupLabel(entry.visitedAt)
    if (!groups[label]) groups[label] = []
    groups[label].push(entry)
    return groups
  }, {})

  const siteOrigins = Object.keys(permissionSites).sort()

  return (
    <div className="browser-settings-page" data-testid="browser-settings-page">
      <aside className="browser-settings-page__sidebar">
        <div className="browser-settings-page__brand">
          <span className="browser-settings-page__brand-title">설정</span>
          <button
            type="button"
            onClick={onClose}
            className="browser-settings-page__close"
            aria-label="설정 닫기"
            data-testid="browser-settings-page-close"
          >
            <X size={15} />
          </button>
        </div>

        <div className="browser-settings-page__search-wrap">
          <Search size={13} className="browser-settings-page__search-icon" />
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="설정 검색"
            className="browser-settings-page__search"
            aria-label="설정 검색"
            data-testid="browser-settings-page-search"
          />
        </div>

        <nav className="browser-settings-page__nav" aria-label="설정 섹션">
          {visibleSections.length === 0 ? (
            <p className="browser-settings-page__nav-empty">일치하는 설정이 없습니다.</p>
          ) : (
            visibleSections.map((section) => {
              const Icon = section.icon
              const isActive = section.id === activeSection
              return (
                <button
                  key={section.id}
                  type="button"
                  onClick={() => setActiveSection(section.id)}
                  aria-current={isActive ? 'page' : undefined}
                  className={`browser-settings-page__nav-item${isActive ? ' browser-settings-page__nav-item--active' : ''}`}
                  data-testid={`browser-settings-page-nav-${section.id}`}
                >
                  <Icon size={15} />
                  <span>{section.label}</span>
                </button>
              )
            })
          )}
        </nav>
      </aside>

      <main className="browser-settings-page__main">
        {notice ? (
          <div className="browser-settings-page__notice" role="status">
            <span>{notice}</span>
            <button type="button" onClick={() => setNotice(null)} aria-label="알림 닫기">
              <X size={12} />
            </button>
          </div>
        ) : null}

        {activeSection === 'profile' ? (
          <section className="browser-settings-page__section" data-testid="browser-settings-page-section-profile">
            <h2 className="browser-settings-page__heading">프로필</h2>

            <div className="browser-settings-page__card browser-settings-page__account">
              {account?.avatarUrl ? (
                <img src={account.avatarUrl} alt="" className="browser-settings-page__avatar" />
              ) : (
                <span className="browser-settings-page__avatar browser-settings-page__avatar--placeholder" aria-hidden="true">
                  <User size={22} />
                </span>
              )}
              <div className="browser-settings-page__account-main">
                <div className="browser-settings-page__account-name">
                  {account?.displayName || (incognito ? '비공개 프로필' : profileName)}
                </div>
                <div className="browser-settings-page__account-meta">
                  {incognito
                    ? '비공개 탐색에서는 기록이 저장되지 않습니다.'
                    : `프로필 저장소: ${profileName}`}
                </div>
              </div>
            </div>

            <h3 className="browser-settings-page__subheading">프로필 설정</h3>
            <p className="browser-settings-page__hint">
              이 브라우저 설정은 <strong>{profileName}</strong> 프로필에 적용됩니다. 계정마다 쿠키, 기록,
              확장 프로그램이 분리되어 서로 섞이지 않습니다.
            </p>
            <ul className="browser-settings-page__rows">
              <li className="browser-settings-page__row">
                <div className="browser-settings-page__row-main">
                  <span className="browser-settings-page__row-title">저장소 격리</span>
                  <span className="browser-settings-page__row-meta">
                    프로필별 파티션을 사용하므로 다른 KAIT 계정과 데이터를 공유하지 않습니다.
                  </span>
                </div>
                <span className="browser-settings-page__badge">사용 중</span>
              </li>
              <li className="browser-settings-page__row">
                <div className="browser-settings-page__row-main">
                  <span className="browser-settings-page__row-title">간편 설정</span>
                  <span className="browser-settings-page__row-meta">
                    기록·권한·다운로드를 빠르게 지우려면 프로필 메뉴의 간편 설정을 사용하세요.
                  </span>
                </div>
              </li>
            </ul>
          </section>
        ) : null}

        {activeSection === 'privacy' ? (
          <section className="browser-settings-page__section" data-testid="browser-settings-page-section-privacy">
            <h2 className="browser-settings-page__heading">개인 정보, 검색 및 서비스</h2>

            <h3 className="browser-settings-page__subheading">콘텐츠 차단</h3>
            <ul className="browser-settings-page__rows">
              <li className="browser-settings-page__row">
                <div className="browser-settings-page__row-main">
                  <span className="browser-settings-page__row-title">광고 및 추적 차단</span>
                  <span className="browser-settings-page__row-meta">
                    {contentBlockingKnown
                      ? contentBlockingEnabled
                        ? '이 프로필에서 차단이 켜져 있습니다.'
                        : '이 프로필에서 차단이 꺼져 있습니다.'
                      : '차단 상태를 확인할 수 없습니다.'}
                  </span>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={contentBlockingEnabled}
                  aria-label="광고 및 추적 차단"
                  onClick={() => void toggleContentBlocking()}
                  disabled={busy || !contentBlockingKnown}
                  className={`browser-settings-page__switch ${contentBlockingEnabled ? 'browser-settings-page__switch--on' : 'browser-settings-page__switch--off'}`}
                  data-testid="browser-settings-page-content-blocking"
                >
                  <span className="browser-settings-page__switch-thumb" />
                </button>
              </li>
            </ul>

            <h3 className="browser-settings-page__subheading">인터넷 사용 기록 삭제</h3>
            <div className="browser-settings-page__field">
              <label className="browser-settings-page__label" htmlFor="browser-settings-page-data-range">
                기간
              </label>
              <select
                id="browser-settings-page-data-range"
                value={dataRange}
                onChange={(event) => setDataRange(event.target.value as HistoryRangeId)}
                className="browser-settings-page__select"
                data-testid="browser-settings-page-data-range"
              >
                {HISTORY_RANGES.map((range) => (
                  <option key={range.id} value={range.id}>
                    {range.label}
                  </option>
                ))}
              </select>
            </div>

            <ul className="browser-settings-page__checks">
              {DATA_TYPE_OPTIONS.map((option) => (
                <li key={option.id}>
                  <label className="browser-settings-page__check">
                    <input
                      type="checkbox"
                      checked={dataTypes[option.id]}
                      onChange={(event) =>
                        setDataTypes((current) => ({ ...current, [option.id]: event.target.checked }))
                      }
                      data-testid={`browser-settings-page-data-${option.id}`}
                    />
                    <span>
                      <span className="browser-settings-page__check-label">{option.label}</span>
                      <span className="browser-settings-page__check-hint">{option.hint}</span>
                    </span>
                  </label>
                </li>
              ))}
            </ul>

            {dataRange !== 'all' ? (
              <p className="browser-settings-page__hint browser-settings-page__hint--warn">
                기간은 방문 기록에만 적용됩니다. Chromium은 쿠키와 캐시의 생성 시각을 남기지 않으므로 해당 항목은
                항상 전체가 삭제됩니다.
              </p>
            ) : null}

            <div className="browser-settings-page__actions">
              <button
                type="button"
                onClick={() => void clearBrowsingData()}
                disabled={busy}
                className="browser-settings-page__danger"
                data-testid="browser-settings-page-clear-data"
              >
                <Trash2 size={13} />
                <span>지금 삭제</span>
              </button>
            </div>
          </section>
        ) : null}

        {activeSection === 'history' ? (
          <section className="browser-settings-page__section" data-testid="browser-settings-page-section-history">
            <h2 className="browser-settings-page__heading">기록</h2>

            <div className="browser-settings-page__toolbar">
              <input
                type="search"
                value={historyQuery}
                onChange={(event) => setHistoryQuery(event.target.value)}
                placeholder="기록 검색"
                className="browser-settings-page__search browser-settings-page__search--inline"
                aria-label="기록 검색"
                data-testid="browser-settings-page-history-search"
              />
              <select
                value={historyRange}
                onChange={(event) => setHistoryRange(event.target.value as HistoryRangeId)}
                className="browser-settings-page__select"
                aria-label="삭제할 기간"
                data-testid="browser-settings-page-history-range"
              >
                {HISTORY_RANGES.map((range) => (
                  <option key={range.id} value={range.id}>
                    {range.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => void deleteHistoryRange()}
                disabled={busy || historyTotal === 0}
                className="browser-settings-page__danger"
                data-testid="browser-settings-page-history-delete"
              >
                <Trash2 size={13} />
                <span>삭제</span>
              </button>
            </div>

            <p className="browser-settings-page__hint">
              {historyTotal === 0
                ? '아직 방문 기록이 없습니다. 방문은 계정 프로필별로 기록됩니다.'
                : `이 프로필에 ${historyTotal}건이 기록되어 있습니다.`}
            </p>

            {historyLoading ? (
              <p className="browser-settings-page__empty">불러오는 중…</p>
            ) : historyEntries.length === 0 ? (
              <p className="browser-settings-page__empty">
                {historyQuery ? '검색과 일치하는 페이지가 없습니다.' : '기록이 없습니다.'}
              </p>
            ) : (
              <div className="browser-settings-page__groups">
                {Object.entries(groupedHistory).map(([label, entries]) => (
                  <div key={label} className="browser-settings-page__group">
                    <div className="browser-settings-page__group-label">{label}</div>
                    <ul className="browser-settings-page__rows">
                      {entries.map((entry) => (
                        <li key={entry.id} className="browser-settings-page__row">
                          <div className="browser-settings-page__row-main">
                            <span className="browser-settings-page__row-title">
                              {entry.title || hostnameOf(entry.url)}
                            </span>
                            <span className="browser-settings-page__row-meta">
                              {hostnameOf(entry.url)} · {formatTime(entry.visitedAt)}
                              {entry.visitCount > 1 ? ` · ${entry.visitCount}회` : ''}
                            </span>
                          </div>
                          <button
                            type="button"
                            onClick={() => void deleteHistoryEntry(entry.id)}
                            className="browser-settings-page__row-action"
                            aria-label={`${entry.title || entry.url} 기록 삭제`}
                          >
                            <X size={13} />
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
            )}
          </section>
        ) : null}

        {activeSection === 'downloads' ? (
          <section className="browser-settings-page__section" data-testid="browser-settings-page-section-downloads">
            <h2 className="browser-settings-page__heading">다운로드</h2>

            <div className="browser-settings-page__toolbar">
              <span className="browser-settings-page__hint">
                {downloads.length === 0
                  ? '이 프로필에 기록된 다운로드가 없습니다.'
                  : `${downloads.length}건이 기록되어 있습니다.`}
              </span>
              <button
                type="button"
                onClick={() => void clearDownloads()}
                disabled={busy || downloads.length === 0}
                className="browser-settings-page__danger"
                data-testid="browser-settings-page-downloads-clear"
              >
                <Trash2 size={13} />
                <span>목록 지우기</span>
              </button>
            </div>

            {downloadsLoading ? (
              <p className="browser-settings-page__empty">불러오는 중…</p>
            ) : downloads.length === 0 ? (
              <p className="browser-settings-page__empty">다운로드한 파일이 여기에 표시됩니다.</p>
            ) : (
              <ul className="browser-settings-page__rows">
                {downloads.map((entry) => (
                  <li key={entry.id} className="browser-settings-page__row">
                    <div className="browser-settings-page__row-main">
                      <span className="browser-settings-page__row-title">{entry.filename}</span>
                      <span className="browser-settings-page__row-meta">
                        {entry.state === 'completed'
                          ? formatBytes(entry.totalBytes || entry.receivedBytes) || '완료'
                          : entry.state}
                        {' · '}
                        {new Date(entry.startedAt).toLocaleString()}
                      </span>
                    </div>
                    <div className="browser-settings-page__row-actions">
                      <button
                        type="button"
                        onClick={() => void openDownload(entry.id)}
                        disabled={!entry.savePath}
                        className="browser-settings-page__row-action"
                        aria-label={`${entry.filename} 열기`}
                      >
                        <ExternalLink size={13} />
                      </button>
                      <button
                        type="button"
                        onClick={() => void revealDownload(entry.id)}
                        disabled={!entry.savePath}
                        className="browser-settings-page__row-action"
                        aria-label={`${entry.filename} 폴더에서 보기`}
                      >
                        <Download size={13} />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        ) : null}

        {activeSection === 'permissions' ? (
          <section className="browser-settings-page__section" data-testid="browser-settings-page-section-permissions">
            <h2 className="browser-settings-page__heading">사이트 권한</h2>
            <p className="browser-settings-page__hint">
              모든 사이트에 적용되는 기본 동작입니다. 사이트별로 결정한 항목은 아래에 표시됩니다.
            </p>

            <ul className="browser-settings-page__rows">
              {permissionCatalog.map((permission) => (
                <li key={permission.id} className="browser-settings-page__row">
                  <div className="browser-settings-page__row-main">
                    <span className="browser-settings-page__row-title">{permission.label}</span>
                    <span className="browser-settings-page__row-meta">{permission.description}</span>
                  </div>
                  <select
                    value={permissionDefaults[permission.id] || 'ask'}
                    onChange={(event) =>
                      void setDefaultDecision(permission.id, event.target.value as PermissionDecision)
                    }
                    className="browser-settings-page__select browser-settings-page__select--compact"
                    aria-label={`${permission.label} 기본값`}
                    data-testid={`browser-settings-page-permission-${permission.id}`}
                  >
                    {DECISION_OPTIONS.map((option) => (
                      <option key={option.id} value={option.id}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                </li>
              ))}
            </ul>

            <h3 className="browser-settings-page__subheading">결정한 사이트</h3>
            {siteOrigins.length === 0 ? (
              <p className="browser-settings-page__empty">
                아직 사이트별 결정이 없습니다. 사이트에서 선택한 내용이 여기에 표시됩니다.
              </p>
            ) : (
              <ul className="browser-settings-page__rows">
                {siteOrigins.map((origin) => (
                  <li key={origin} className="browser-settings-page__row">
                    <div className="browser-settings-page__row-main">
                      <span className="browser-settings-page__row-title">{origin}</span>
                      <span className="browser-settings-page__row-meta">
                        {Object.entries(permissionSites[origin] || {})
                          .map(([permissionId, decision]) => {
                            const label =
                              permissionCatalog.find((item) => item.id === permissionId)?.label || permissionId
                            return `${label}: ${decision}`
                          })
                          .join(' · ')}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => void clearSitePermission(origin)}
                      className="browser-settings-page__row-action"
                      aria-label={`${origin} 권한 초기화`}
                    >
                      <Trash2 size={13} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        ) : null}

        {activeSection === 'extensions' ? (
          <section className="browser-settings-page__section" data-testid="browser-settings-page-section-extensions">
            <h2 className="browser-settings-page__heading">확장 프로그램</h2>
            <p className="browser-settings-page__hint">
              Chrome 웹스토어에서 설치한 확장 프로그램입니다. 핀으로 툴바에 고정하고 스위치로 켜고 끕니다.
            </p>

            <BrowserStoreExtensionsPanel
              profileName={profileName}
              incognito={incognito}
              items={storeExtensions.items}
              isLoading={storeExtensions.isLoading}
              error={storeExtensions.error}
              runtimeReady={storeExtensions.runtimeReady}
              onReload={storeExtensions.reload}
              onPatchItem={storeExtensions.patchItem}
              onOpenUrl={onNavigate}
              onOpenPopup={onOpenExtensionPopup}
            />
          </section>
        ) : null}

        {activeSection === 'about' ? (
          <section className="browser-settings-page__section" data-testid="browser-settings-page-section-about">
            <h2 className="browser-settings-page__heading">정보</h2>

            <ul className="browser-settings-page__rows">
              <li className="browser-settings-page__row">
                <div className="browser-settings-page__row-main">
                  <span className="browser-settings-page__row-title">Chromium</span>
                  <span className="browser-settings-page__row-meta">이 브라우저를 렌더링하는 엔진 버전</span>
                </div>
                <span className="browser-settings-page__value">{versions.chrome || '알 수 없음'}</span>
              </li>
              <li className="browser-settings-page__row">
                <div className="browser-settings-page__row-main">
                  <span className="browser-settings-page__row-title">Electron</span>
                  <span className="browser-settings-page__row-meta">데스크톱 런타임 버전</span>
                </div>
                <span className="browser-settings-page__value">{versions.electron || '알 수 없음'}</span>
              </li>
              <li className="browser-settings-page__row">
                <div className="browser-settings-page__row-main">
                  <span className="browser-settings-page__row-title">Node</span>
                  <span className="browser-settings-page__row-meta">메인 프로세스 런타임 버전</span>
                </div>
                <span className="browser-settings-page__value">{versions.node || '알 수 없음'}</span>
              </li>
              <li className="browser-settings-page__row">
                <div className="browser-settings-page__row-main">
                  <span className="browser-settings-page__row-title">현재 프로필</span>
                  <span className="browser-settings-page__row-meta">설정이 적용되는 프로필 저장소</span>
                </div>
                <span className="browser-settings-page__value">{profileName}</span>
              </li>
            </ul>

            <div className="browser-settings-page__actions">
              <button
                type="button"
                onClick={() => onNavigate('https://chromewebstore.google.com/')}
                className="browser-settings-page__link-button"
              >
                <ExternalLink size={13} />
                <span>Chrome 웹스토어 열기</span>
              </button>
            </div>
          </section>
        ) : null}
      </main>
    </div>
  )
}

export default BrowserSettingsPage
