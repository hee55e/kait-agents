import { useCallback, useEffect, useState } from 'react'
import { Clock, Download, History, Shield, Trash2, X } from 'lucide-react'

import { Modal, ModalBody } from '../../../ui/Modal'

// Browser settings surface. Chrome and Edge both put history, site data, permissions
// and downloads behind one entry point, so this follows that shape rather than
// scattering the same controls across the profile menu.
type SettingsTab = 'history' | 'privacy' | 'permissions' | 'downloads'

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

interface BrowserSettingsModalProps {
  open: boolean
  profileName: string
  onClose: () => void
}

// Chrome's own ranges. "All time" is the only one that also clears cache and cookies,
// because Electron's clearData() has no time filter.
const HISTORY_RANGES = [
  { id: 'hour', label: 'Last hour', hours: 1 },
  { id: 'day', label: 'Last 24 hours', hours: 24 },
  { id: 'week', label: 'Last 7 days', hours: 24 * 7 },
  { id: 'month', label: 'Last 4 weeks', hours: 24 * 28 },
  { id: 'all', label: 'All time', hours: null },
] as const

type HistoryRangeId = (typeof HISTORY_RANGES)[number]['id']

const DATA_TYPE_OPTIONS = [
  { id: 'history', label: 'Browsing history', hint: 'Pages you visited' },
  { id: 'cookies', label: 'Cookies and site data', hint: 'Signs you out of sites' },
  { id: 'cache', label: 'Cached images and files', hint: 'Frees disk space' },
  { id: 'siteData', label: 'Site storage', hint: 'Local storage, IndexedDB, service workers' },
  { id: 'downloads', label: 'Download history', hint: 'Removes the list, not the files' },
] as const

type DataTypeId = (typeof DATA_TYPE_OPTIONS)[number]['id']

const DECISION_OPTIONS: Array<{ id: PermissionDecision; label: string }> = [
  { id: 'ask', label: 'Ask' },
  { id: 'allow', label: 'Allow' },
  { id: 'block', label: 'Block' },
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

function startOfDay(date: Date) {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
}

// Grouping by day is what makes a history list scannable; a flat list of timestamps
// is technically complete but unreadable.
function groupLabel(isoValue: string) {
  const parsed = Date.parse(isoValue)
  if (Number.isNaN(parsed)) return 'Earlier'
  const today = startOfDay(new Date())
  const day = startOfDay(new Date(parsed))
  const dayDiff = Math.round((today - day) / (24 * 60 * 60 * 1000))
  if (dayDiff <= 0) return 'Today'
  if (dayDiff === 1) return 'Yesterday'
  if (dayDiff < 7) return 'Earlier this week'
  return new Date(parsed).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' })
}

function formatTime(isoValue: string) {
  const parsed = Date.parse(isoValue)
  if (Number.isNaN(parsed)) return ''
  return new Date(parsed).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

function hostnameOf(url: string) {
  try {
    return new URL(url).hostname
  } catch {
    return url
  }
}

function BrowserSettingsModal({ open, profileName, onClose }: BrowserSettingsModalProps) {
  const [activeTab, setActiveTab] = useState<SettingsTab>('history')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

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

  const loadHistory = useCallback(
    async (query: string) => {
      const api = getBrowserApi()
      if (!api?.history?.list) return
      setHistoryLoading(true)
      try {
        const result = await api.history.list(profileName, { query, limit: 500 })
        if (result?.success) {
          setHistoryEntries(Array.isArray(result.entries) ? (result.entries as HistoryEntry[]) : [])
          setHistoryTotal(Number(result.total) || 0)
        }
      } catch {
        setNotice('Could not load browsing history.')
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
      setNotice('Could not load downloads.')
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
      setNotice('Could not load site permissions.')
    }
  }, [profileName])

  useEffect(() => {
    if (!open) return
    setNotice(null)
    void loadHistory('')
    void loadDownloads()
    void loadPermissions()
  }, [open, loadHistory, loadDownloads, loadPermissions])

  useEffect(() => {
    if (!open || activeTab !== 'history') return
    const timeoutId = window.setTimeout(() => {
      void loadHistory(historyQuery)
    }, 200)
    return () => window.clearTimeout(timeoutId)
  }, [open, activeTab, historyQuery, loadHistory])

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
        setNotice(`Removed ${Number(result.removed) || 0} history ${Number(result.removed) === 1 ? 'entry' : 'entries'}.`)
        await loadHistory(historyQuery)
      } else {
        setNotice(result?.error || 'Could not remove history.')
      }
    } catch {
      setNotice('Could not remove history.')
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
      setNotice('Could not remove that entry.')
    }
  }

  const clearBrowsingData = async () => {
    const api = getBrowserApi()
    if (!api?.data?.clear) return
    const selected = DATA_TYPE_OPTIONS.filter((option) => dataTypes[option.id]).map((option) => option.id)
    if (selected.length === 0) {
      setNotice('Select at least one item to clear.')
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
        setNotice('Browsing data cleared.')
        await loadHistory(historyQuery)
        await loadDownloads()
      } else {
        const failed = Object.entries(result?.results || {})
          .filter(([, value]) => !value?.success)
          .map(([key]) => key)
        setNotice(failed.length > 0 ? `Could not clear: ${failed.join(', ')}` : result?.error || 'Could not clear data.')
      }
    } catch {
      setNotice('Could not clear browsing data.')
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
      setNotice('Could not update that permission.')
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
      setNotice('Could not reset that site.')
    }
  }

  const openDownload = async (downloadId: string) => {
    const api = getBrowserApi()
    if (!api?.downloads) return
    const result = await api.downloads.open(profileName, downloadId)
    if (!result?.success) setNotice(result?.error || 'Could not open that file.')
  }

  const revealDownload = async (downloadId: string) => {
    const api = getBrowserApi()
    if (!api?.downloads) return
    const result = await api.downloads.reveal(profileName, downloadId)
    if (!result?.success) setNotice(result?.error || 'Could not show that file.')
  }

  const clearDownloads = async () => {
    const api = getBrowserApi()
    if (!api?.downloads) return
    setBusy(true)
    try {
      const result = await api.downloads.clear(profileName)
      if (result?.success) {
        setDownloads([])
        setNotice('Download history cleared. Files on disk were kept.')
      }
    } catch {
      setNotice('Could not clear the download list.')
    } finally {
      setBusy(false)
    }
  }

  const tabs: Array<{ id: SettingsTab; label: string; icon: typeof History }> = [
    { id: 'history', label: 'History', icon: History },
    { id: 'privacy', label: 'Privacy and data', icon: Shield },
    { id: 'permissions', label: 'Site permissions', icon: Shield },
    { id: 'downloads', label: 'Downloads', icon: Download },
  ]

  const groupedHistory = historyEntries.reduce<Record<string, HistoryEntry[]>>((groups, entry) => {
    const label = groupLabel(entry.visitedAt)
    if (!groups[label]) groups[label] = []
    groups[label].push(entry)
    return groups
  }, {})

  const siteOrigins = Object.keys(permissionSites).sort()

  return (
    <Modal open={open} onClose={onClose} size="lg" showCloseButton={false} trapFocus>
      <div className="browser-settings">
        <header className="browser-settings__header">
          <div>
            <h2 className="browser-settings__title">Browser settings</h2>
            <p className="browser-settings__subtitle">{profileName}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="browser-settings__close"
            aria-label="Close settings"
            data-testid="browser-settings-close"
          >
            <X size={16} />
          </button>
        </header>

        <nav className="browser-settings__tabs" aria-label="Settings sections">
          {tabs.map((tab) => {
            const Icon = tab.icon
            const isActive = activeTab === tab.id
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                aria-current={isActive ? 'page' : undefined}
                className={`browser-settings__tab${isActive ? ' browser-settings__tab--active' : ''}`}
                data-testid={`browser-settings-tab-${tab.id}`}
              >
                <Icon size={14} />
                <span>{tab.label}</span>
              </button>
            )
          })}
        </nav>

        <ModalBody className="browser-settings__body">
          {notice ? (
            <div className="browser-settings__notice" role="status">
              {notice}
            </div>
          ) : null}

          {activeTab === 'history' ? (
            <section className="browser-settings__section">
              <div className="browser-settings__toolbar">
                <input
                  type="search"
                  value={historyQuery}
                  onChange={(event) => setHistoryQuery(event.target.value)}
                  placeholder="Search history"
                  className="browser-settings__search"
                  aria-label="Search history"
                  data-testid="browser-settings-history-search"
                />
                <select
                  value={historyRange}
                  onChange={(event) => setHistoryRange(event.target.value as HistoryRangeId)}
                  className="browser-settings__select"
                  aria-label="Time range to remove"
                  data-testid="browser-settings-history-range"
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
                  className="browser-settings__danger"
                  data-testid="browser-settings-history-delete"
                >
                  <Trash2 size={13} />
                  <span>Remove</span>
                </button>
              </div>

              <p className="browser-settings__hint">
                {historyTotal === 0
                  ? 'No browsing history yet. Visits are recorded per account profile.'
                  : `${historyTotal} ${historyTotal === 1 ? 'entry' : 'entries'} recorded for this profile.`}
              </p>

              {historyLoading ? (
                <p className="browser-settings__empty">Loading…</p>
              ) : historyEntries.length === 0 ? (
                <p className="browser-settings__empty">
                  {historyQuery ? 'No pages match that search.' : 'Nothing recorded yet.'}
                </p>
              ) : (
                <div className="browser-settings__groups">
                  {Object.entries(groupedHistory).map(([label, entries]) => (
                    <div key={label} className="browser-settings__group">
                      <div className="browser-settings__group-label">{label}</div>
                      <ul className="browser-settings__list">
                        {entries.map((entry) => (
                          <li key={entry.id} className="browser-settings__row">
                            <div className="browser-settings__row-main">
                              <span className="browser-settings__row-title">
                                {entry.title || hostnameOf(entry.url)}
                              </span>
                              <span className="browser-settings__row-meta">
                                {hostnameOf(entry.url)} · {formatTime(entry.visitedAt)}
                                {entry.visitCount > 1 ? ` · ${entry.visitCount} visits` : ''}
                              </span>
                            </div>
                            <button
                              type="button"
                              onClick={() => void deleteHistoryEntry(entry.id)}
                              className="browser-settings__row-action"
                              aria-label={`Remove ${entry.title || entry.url} from history`}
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

          {activeTab === 'privacy' ? (
            <section className="browser-settings__section">
              <div className="browser-settings__field">
                <label className="browser-settings__label" htmlFor="browser-settings-data-range">
                  Time range
                </label>
                <select
                  id="browser-settings-data-range"
                  value={dataRange}
                  onChange={(event) => setDataRange(event.target.value as HistoryRangeId)}
                  className="browser-settings__select"
                  data-testid="browser-settings-data-range"
                >
                  {HISTORY_RANGES.map((range) => (
                    <option key={range.id} value={range.id}>
                      {range.label}
                    </option>
                  ))}
                </select>
              </div>

              <ul className="browser-settings__checks">
                {DATA_TYPE_OPTIONS.map((option) => (
                  <li key={option.id} className="browser-settings__check-row">
                    <label className="browser-settings__check">
                      <input
                        type="checkbox"
                        checked={dataTypes[option.id]}
                        onChange={(event) =>
                          setDataTypes((current) => ({ ...current, [option.id]: event.target.checked }))
                        }
                        data-testid={`browser-settings-data-${option.id}`}
                      />
                      <span>
                        <span className="browser-settings__check-label">{option.label}</span>
                        <span className="browser-settings__check-hint">{option.hint}</span>
                      </span>
                    </label>
                  </li>
                ))}
              </ul>

              {dataRange !== 'all' ? (
                <p className="browser-settings__hint browser-settings__hint--warn">
                  The time range applies to browsing history only. Chromium does not record when a cookie or
                  cache entry was created, so those are always cleared in full.
                </p>
              ) : null}

              <div className="browser-settings__actions">
                <button
                  type="button"
                  onClick={() => void clearBrowsingData()}
                  disabled={busy}
                  className="browser-settings__danger"
                  data-testid="browser-settings-clear-data"
                >
                  <Trash2 size={13} />
                  <span>Clear data</span>
                </button>
              </div>
            </section>
          ) : null}

          {activeTab === 'permissions' ? (
            <section className="browser-settings__section">
              <p className="browser-settings__hint">
                Default behaviour for every site. Sites you have decided on are listed below.
              </p>
              <ul className="browser-settings__list">
                {permissionCatalog.map((permission) => (
                  <li key={permission.id} className="browser-settings__row">
                    <div className="browser-settings__row-main">
                      <span className="browser-settings__row-title">{permission.label}</span>
                      <span className="browser-settings__row-meta">{permission.description}</span>
                    </div>
                    <select
                      value={permissionDefaults[permission.id] || 'ask'}
                      onChange={(event) =>
                        void setDefaultDecision(permission.id, event.target.value as PermissionDecision)
                      }
                      className="browser-settings__select browser-settings__select--compact"
                      aria-label={`Default for ${permission.label}`}
                      data-testid={`browser-settings-permission-${permission.id}`}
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

              <div className="browser-settings__group-label browser-settings__group-label--spaced">
                Sites you decided for
              </div>
              {siteOrigins.length === 0 ? (
                <p className="browser-settings__empty">
                  No site-specific decisions yet. Choices you make on a site appear here.
                </p>
              ) : (
                <ul className="browser-settings__list">
                  {siteOrigins.map((origin) => (
                    <li key={origin} className="browser-settings__row">
                      <div className="browser-settings__row-main">
                        <span className="browser-settings__row-title">{origin}</span>
                        <span className="browser-settings__row-meta">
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
                        className="browser-settings__row-action"
                        aria-label={`Reset permissions for ${origin}`}
                      >
                        <Trash2 size={13} />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          ) : null}

          {activeTab === 'downloads' ? (
            <section className="browser-settings__section">
              <div className="browser-settings__toolbar">
                <span className="browser-settings__hint">
                  {downloads.length === 0
                    ? 'No downloads recorded for this profile.'
                    : `${downloads.length} ${downloads.length === 1 ? 'download' : 'downloads'} recorded.`}
                </span>
                <button
                  type="button"
                  onClick={() => void clearDownloads()}
                  disabled={busy || downloads.length === 0}
                  className="browser-settings__danger"
                  data-testid="browser-settings-downloads-clear"
                >
                  <Trash2 size={13} />
                  <span>Clear list</span>
                </button>
              </div>

              {downloadsLoading ? (
                <p className="browser-settings__empty">Loading…</p>
              ) : downloads.length === 0 ? (
                <p className="browser-settings__empty">Files you download appear here.</p>
              ) : (
                <ul className="browser-settings__list">
                  {downloads.map((entry) => (
                    <li key={entry.id} className="browser-settings__row">
                      <div className="browser-settings__row-main">
                        <span className="browser-settings__row-title">{entry.filename}</span>
                        <span className="browser-settings__row-meta">
                          {entry.state === 'completed'
                            ? formatBytes(entry.totalBytes || entry.receivedBytes) || 'Completed'
                            : entry.state}
                          {' · '}
                          {new Date(entry.startedAt).toLocaleString()}
                        </span>
                      </div>
                      <div className="browser-settings__row-actions">
                        <button
                          type="button"
                          onClick={() => void openDownload(entry.id)}
                          disabled={!entry.savePath}
                          className="browser-settings__row-action"
                          aria-label={`Open ${entry.filename}`}
                        >
                          <Clock size={13} />
                        </button>
                        <button
                          type="button"
                          onClick={() => void revealDownload(entry.id)}
                          disabled={!entry.savePath}
                          className="browser-settings__row-action"
                          aria-label={`Show ${entry.filename} in folder`}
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
        </ModalBody>
      </div>
    </Modal>
  )
}

export default BrowserSettingsModal
