import { useEffect, useMemo, useRef, useState, type ReactElement } from 'react'
import { shallow } from 'zustand/shallow'
import { Cable, ChevronDown, Loader2, MoreHorizontal, Plus, RefreshCw, Settings2, Trash2, X } from 'lucide-react'

import apiClient from '../../api/client'
import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'
import SettingsSearchField from './shared/SettingsSearchField'
import SettingsBadge from './shared/SettingsBadge'
import LocalMcpRuntimePolicyPanel from '../connectors/LocalMcpRuntimePolicyPanel'
import { resolveConnectorPresentation } from '../connectors/shared/connectorLocalization'

type ConnectorFilter = 'all' | 'connected' | 'disconnected'
type CustomTransport = 'sse' | 'http' | 'stdio'

interface ConnectorRow {
  id: string
  display_name?: string
  description?: string
  icon_url?: string
  is_custom?: boolean
  is_connected: boolean
  status?: string
  connector_type?: string
  type?: string
}

const ATTENTION_STATUSES = new Set(['error', 'expired', 'reauth_required', 'invalid_config'])

/** Row groups, in the order the reference lists them. */
const SECTION_ORDER = ['attention', 'connected', 'disconnected'] as const
type ConnectorSectionKey = (typeof SECTION_ORDER)[number]

/**
 * A connector belongs to exactly one group. Attention wins over connected:
 * a row whose credentials expired is still "connected" in the store but is
 * the thing the owner must act on, so it belongs in 주의 필요.
 */
function sectionOf(connector: ConnectorRow): ConnectorSectionKey {
  if (connector.status && ATTENTION_STATUSES.has(connector.status)) return 'attention'
  if (connector.is_connected) return 'connected'
  return 'disconnected'
}

function ConnectorMark({ connector }: { connector: ConnectorRow }): ReactElement {
  const icon = connector.icon_url?.trim()
  let inner: ReactElement
  if (icon && (icon.startsWith('http') || icon.startsWith('/') || icon.startsWith('data:'))) {
    inner = <img src={icon} alt="" className="h-5 w-5 rounded object-contain" />
  } else if (icon && [...icon].length <= 3) {
    inner = <span className="text-base leading-none">{icon}</span>
  } else {
    inner = <Cable size={15} className="text-ide-muted" />
  }
  return (
    <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md" aria-hidden>
      {inner}
    </span>
  )
}

export default function ConnectorsSettingsSection() {
  const { t } = useTranslation()

  const {
    connectors,
    connectorsLoading,
    loadConnectors,
    disconnectConnector,
    openConnectorsModal,
    closeUserSettings,
  } = useStore((state) => ({
    connectors: (state.connectors ?? []) as ConnectorRow[],
    connectorsLoading: state.connectorsLoading as boolean,
    loadConnectors: state.loadConnectors as (options?: { force?: boolean }) => Promise<unknown>,
    disconnectConnector: state.disconnectConnector as (id: string) => Promise<boolean>,
    openConnectorsModal: state.openConnectorsModal as (options?: { mode?: 'manage' }) => void,
    closeUserSettings: state.closeUserSettings,
  }), shallow)

  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<ConnectorFilter>('all')
  const [addOpen, setAddOpen] = useState(false)
  const [showCustom, setShowCustom] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [menuId, setMenuId] = useState<string | null>(null)
  const addMenuRef = useRef<HTMLDivElement | null>(null)
  const rowMenuRef = useRef<HTMLDivElement | null>(null)

  // Custom connector form state
  const [customName, setCustomName] = useState('')
  const [customTransport, setCustomTransport] = useState<CustomTransport>('sse')
  const [customUrl, setCustomUrl] = useState('')
  const [customCommand, setCustomCommand] = useState('')
  const [customArgs, setCustomArgs] = useState('')
  const [customSubmitting, setCustomSubmitting] = useState(false)

  useEffect(() => {
    void loadConnectors()
  }, [loadConnectors])

  useEffect(() => {
    if (!addOpen) return
    const onDown = (event: MouseEvent) => {
      if (addMenuRef.current && !addMenuRef.current.contains(event.target as Node)) setAddOpen(false)
    }
    window.addEventListener('mousedown', onDown)
    return () => window.removeEventListener('mousedown', onDown)
  }, [addOpen])

  useEffect(() => {
    if (!menuId) return
    const onDown = (event: MouseEvent) => {
      if (rowMenuRef.current && !rowMenuRef.current.contains(event.target as Node)) setMenuId(null)
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuId(null)
    }
    window.addEventListener('mousedown', onDown)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('mousedown', onDown)
      window.removeEventListener('keydown', onKey)
    }
  }, [menuId])

  const filtered = useMemo(() => {
    const keyword = query.trim().toLowerCase()
    return connectors
      .map((connector) => {
        const presentation = resolveConnectorPresentation(connector, t)
        return { ...connector, display_name: presentation.displayName, description: presentation.description }
      })
      .filter((c) => (filter === 'all' ? true : filter === 'connected' ? c.is_connected : !c.is_connected))
      .filter((c) => {
        if (!keyword) return true
        return [c.display_name, c.id, c.description, c.type, c.connector_type].some((value) =>
          String(value || '').toLowerCase().includes(keyword)
        )
      })
      .sort((a, b) => (a.display_name || a.id).localeCompare(b.display_name || b.id))
  }, [connectors, filter, query, t])

  // Grouping replaces the per-row "연결됨" label: the section already says it,
  // so repeating it on 48 rows was pure noise. The reference does the same.
  const sections = useMemo(() => {
    const buckets: Record<ConnectorSectionKey, typeof filtered> = {
      attention: [],
      connected: [],
      disconnected: [],
    }
    for (const connector of filtered) buckets[sectionOf(connector)].push(connector)
    return SECTION_ORDER
      .filter((key) => buckets[key].length > 0)
      .map((key) => ({ key, rows: buckets[key] }))
  }, [filtered])

  const openManager = () => {
    setAddOpen(false)
    setMenuId(null)
    openConnectorsModal({ mode: 'manage' })
  }

  const handleDisconnect = async (connector: ConnectorRow) => {
    if (!window.confirm(t('userSettings.connectors.disconnectConfirm', { name: connector.display_name || connector.id }))) return
    setBusyId(connector.id)
    try {
      await disconnectConnector(connector.id)
      await loadConnectors({ force: true })
    } finally {
      setBusyId(null)
    }
  }

  const resetCustomForm = () => {
    setCustomName('')
    setCustomTransport('sse')
    setCustomUrl('')
    setCustomCommand('')
    setCustomArgs('')
  }

  const canSubmitCustom = customName.trim().length > 0
    && (customTransport === 'stdio' ? customCommand.trim().length > 0 : customUrl.trim().length > 0)

  const handleCreateCustom = async () => {
    if (!canSubmitCustom || customSubmitting) return
    setCustomSubmitting(true)
    try {
      await apiClient.createConnectorDirect({
        display_name: customName.trim(),
        transport: customTransport,
        mcp_server_url: customTransport === 'stdio' ? undefined : customUrl.trim(),
        command: customTransport === 'stdio' ? customCommand.trim() : undefined,
        args: customTransport === 'stdio'
          ? customArgs.split(/\s+/).map((part) => part.trim()).filter(Boolean)
          : undefined,
      })
      resetCustomForm()
      setShowCustom(false)
      await loadConnectors({ force: true })
    } catch (error) {
      console.error('[ConnectorsSettingsSection] failed to create custom connector', error)
      window.alert(t('connectors.addCustom.failed'))
    } finally {
      setCustomSubmitting(false)
    }
  }

  const renderRow = (connector: ConnectorRow, isLastInSection: boolean): ReactElement => {
    const section = sectionOf(connector)
    const menuOpen = menuId === connector.id
    const name = connector.display_name || connector.id
    // Always render a subtitle so every row keeps the same 61px rhythm; the
    // reference has no row without one.
    const subtitle = connector.description?.trim()
      || [connector.type || connector.connector_type, connector.id].filter(Boolean).join(' · ')

    return (
      <div key={connector.id} className="flex items-center gap-4" data-connector-row={connector.id}>
        <ConnectorMark connector={connector} />
        <div
          // Fixed 61px (border-box, hairline included) so the rhythm cannot drift:
          // padding + fractional line-heights rounded differently on every row
          // (59/60/61/62px) and the reference pitch is a flat 61px.
          className={`flex h-[61px] min-w-0 flex-1 items-center gap-2 ${
            isLastInSection ? '' : 'border-b border-[var(--settings-hairline)]'
          }`}
        >
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="truncate text-sm font-medium text-ide-text">{name}</span>
              {connector.is_custom ? <SettingsBadge tone="neutral">{t('userSettings.connectors.customBadge')}</SettingsBadge> : null}
            </div>
            <p className="mt-0.5 truncate text-xs text-ide-muted">{subtitle}</p>
          </div>
          <div className="flex shrink-0 items-center justify-end gap-2">
            {section === 'attention' ? (
              <span className="text-xs text-ide-warning">{t('userSettings.connectors.status.attention')}</span>
            ) : null}
            {section === 'attention' ? (
              <button type="button" className="btn-secondary !px-3 !py-1 !min-h-[28px] text-xs" onClick={openManager}>
                {t('userSettings.connectors.manage')}
              </button>
            ) : null}
            {section === 'disconnected' ? (
              <button type="button" className="btn-secondary !px-3 !py-1 !min-h-[28px] text-xs" onClick={openManager}>
                {t('userSettings.connectors.connect')}
              </button>
            ) : null}
            {connector.id === 'native-generate' ? (
              <button
                type="button"
                className="btn-secondary !px-3 !py-1 !min-h-[28px] text-xs"
                onClick={() => { closeUserSettings(); openManager() }}
              >
                {t('userSettings.connectors.manage')}
              </button>
            ) : null}

            {/* Overflow holds only actions that are not already visible on the
                row, so no menu can open onto duplicates. */}
            {section === 'connected' ? (
              <div ref={menuOpen ? rowMenuRef : null} className="relative">
                <button
                  type="button"
                  className="btn-icon-sm"
                  onClick={() => setMenuId(menuOpen ? null : connector.id)}
                  aria-haspopup="menu"
                  aria-expanded={menuOpen}
                  title={t('userSettings.connectors.more')}
                >
                  <MoreHorizontal size={14} />
                </button>
                {menuOpen ? (
                  <div className="popup-surface-solid absolute right-0 top-full z-20 mt-1 w-44 rounded-2xl py-1" role="menu">
                    {connector.id === 'native-generate' ? null : (
                      <button
                        type="button"
                        role="menuitem"
                        className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs text-ide-text transition-colors hover:bg-ide-hover"
                        onClick={openManager}
                      >
                        <Settings2 size={14} className="text-ide-muted" />
                        {t('userSettings.connectors.manage')}
                      </button>
                    )}
                    <button
                      type="button"
                      role="menuitem"
                      className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs text-ide-error transition-colors hover:bg-ide-hover"
                      onClick={() => { setMenuId(null); void handleDisconnect(connector) }}
                      disabled={busyId === connector.id}
                    >
                      {busyId === connector.id ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
                      {t('userSettings.connectors.disconnect')}
                    </button>
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-5">
      {/* Header — the reference list page opens at the search row and has no
          page title or blurb above it (01-plugins.png). The hero repeated the
          sidebar entry, and its 49/79 counter belongs beside the filters
          rather than as a heading. */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-[minmax(0,1fr)_auto] md:items-center">
        <SettingsSearchField value={query} onChange={setQuery} placeholder={t('userSettings.connectors.searchPlaceholder')} />
        <div className="flex shrink-0 items-center gap-1.5">
          {/* Filter sits next to the search field, as in the reference
              (search → 전체/커넥터/Skills → list icon). It was previously
              pushed behind the add button, which read as an action rather
              than as the list's own control. */}
          <div className="flex items-center gap-0.5 rounded-lg p-0.5">
            {(['all', 'connected', 'disconnected'] as ConnectorFilter[]).map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => setFilter(item)}
                className={`inline-flex h-7 items-center rounded-md px-3 text-xs transition-colors ${
                  filter === item ? 'bg-ide-bg text-ide-text' : 'text-ide-muted hover:text-ide-text'
                }`}
              >
                {t(`userSettings.connectors.filters.${item}`)}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="btn-icon-sm"
            onClick={() => void loadConnectors({ force: true })}
            disabled={connectorsLoading}
            title={t('userSettings.connectors.refresh')}
          >
            <RefreshCw size={14} className={connectorsLoading ? 'animate-spin' : ''} />
          </button>
          <div ref={addMenuRef} className="relative">
            <button
              type="button"
              className="btn-secondary !py-0 !px-3 !min-h-[28px] text-xs"
              onClick={() => setAddOpen((prev) => !prev)}
              aria-expanded={addOpen}
            >
              <Plus size={14} />
              {t('userSettings.connectors.add')}
              <ChevronDown size={13} className={addOpen ? 'rotate-180 transition-transform' : 'transition-transform'} />
            </button>
            {addOpen ? (
              <div className="popup-surface-solid absolute right-0 top-full z-20 mt-1 w-56 rounded-2xl py-1">
                <button
                  type="button"
                  className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs text-ide-text transition-colors hover:bg-ide-hover"
                  onClick={openManager}
                >
                  <Settings2 size={14} className="text-ide-muted" />
                  {t('userSettings.connectors.addOpenManager')}
                </button>
                <button
                  type="button"
                  className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs text-ide-text transition-colors hover:bg-ide-hover"
                  onClick={() => {
                    setAddOpen(false)
                    setShowCustom(true)
                  }}
                >
                  <Plus size={14} className="text-ide-muted" />
                  {t('userSettings.connectors.addCustom')}
                </button>
              </div>
            ) : null}
          </div>
        </div>
      </div>

      <LocalMcpRuntimePolicyPanel onChanged={() => loadConnectors({ force: true })} />
      {/* Custom connector form */}
      {showCustom ? (
        <div className="settings-surface rounded-2xl p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-sm font-medium text-ide-text">{t('connectors.addCustom.title')}</h4>
            <button type="button" className="btn-icon-sm" onClick={() => setShowCustom(false)} title={t('common.close')}>
              <X size={14} />
            </button>
          </div>
          <p className="text-xs text-ide-muted">{t('userSettings.connectors.customFormHint')}</p>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-12">
            <div className="field md:col-span-5">
              <label className="field-label">{t('connectors.addCustom.displayName')}</label>
              <input
                type="text"
                className="input"
                value={customName}
                onChange={(event) => setCustomName(event.target.value)}
                placeholder={t('connectors.addCustom.displayNamePlaceholder')}
              />
            </div>
            <div className="field md:col-span-3">
              <label className="field-label">{t('connectors.addCustom.transportType')}</label>
              <select
                className="select"
                value={customTransport}
                onChange={(event) => setCustomTransport(event.target.value as CustomTransport)}
                aria-label={t('connectors.addCustom.transportType')}
              >
                <option value="sse">SSE</option>
                <option value="http">HTTP</option>
                <option value="stdio">stdio</option>
              </select>
            </div>
            {customTransport === 'stdio' ? (
              <>
                <div className="field md:col-span-4">
                  <label className="field-label">{t('connectors.addCustom.command')}</label>
                  <input type="text" className="input" value={customCommand} onChange={(event) => setCustomCommand(event.target.value)} placeholder="npx" />
                </div>
                <div className="field md:col-span-12">
                  <label className="field-label">{t('connectors.addCustom.arguments')}</label>
                  <input type="text" className="input" value={customArgs} onChange={(event) => setCustomArgs(event.target.value)} placeholder="-y @scope/server" />
                </div>
              </>
            ) : (
              <div className="field md:col-span-4">
                <label className="field-label">{t('connectors.addCustom.serverUrl')}</label>
                <input type="url" className="input" value={customUrl} onChange={(event) => setCustomUrl(event.target.value)} placeholder="https://mcp.example.com/sse" />
              </div>
            )}
          </div>
          <div className="flex justify-end">
            <button type="button" className="btn-primary" onClick={() => void handleCreateCustom()} disabled={!canSubmitCustom || customSubmitting}>
              {customSubmitting ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />}
              {t('connectors.addCustom.submit')}
            </button>
          </div>
        </div>
      ) : null}

      {/* List */}
      {connectorsLoading && connectors.length === 0 ? (
        <div className="flex items-center justify-center py-12 text-ide-muted">
          <Loader2 size={20} className="mr-2 animate-spin" /> {t('userSettings.connectors.loading')}
        </div>
      ) : sections.length === 0 ? (
        <div className="py-12 text-center text-sm text-ide-muted">
          {t('userSettings.connectors.empty')}
          <div className="mt-1 text-xs">{t('userSettings.connectors.emptyHint')}</div>
        </div>
      ) : (
        <div className="space-y-7">
          {sections.map((section) => (
            <section key={section.key} data-connector-section={section.key}>
              <h4 className="mb-3 text-sm font-medium text-ide-text">
                {t(`userSettings.connectors.sections.${section.key}`)}
              </h4>
              <div>{section.rows.map((connector, index) => renderRow(connector, index === section.rows.length - 1))}</div>
            </section>
          ))}
        </div>
      )}
    </div>
  )
}
