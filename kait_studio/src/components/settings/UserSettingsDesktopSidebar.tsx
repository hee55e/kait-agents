import clsx from 'clsx'
import { ExternalLink, Search } from 'lucide-react'
import { useMemo, useState } from 'react'

import { useTranslation } from '../../locales'
import {
  USER_SETTINGS_DESKTOP_NAV_GROUPS,
  USER_SETTINGS_TAB_ITEMS,
  type UserSettingsTabId,
} from './userSettingsNavigation.contract'

interface UserSettingsDesktopSidebarProps {
  activeTab: UserSettingsTabId
  email?: string
  onSelectTab: (tabId: UserSettingsTabId) => void
}

function UserSettingsDesktopSidebar({ activeTab, email, onSelectTab }: UserSettingsDesktopSidebarProps) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')

  const normalizedQuery = query.trim().toLowerCase()

  // The reference puts a search field at the top of the sidebar. It filters
  // for real — a search box that only decorates the frame is exactly the kind
  // of anti-pattern this pass is removing. Matching runs against the compact
  // label the row actually shows plus the full title, so "테마" and "테마 & 스타일"
  // both find the appearance tab.
  const visibleGroups = useMemo(() => {
    if (!normalizedQuery) return USER_SETTINGS_DESKTOP_NAV_GROUPS

    return USER_SETTINGS_DESKTOP_NAV_GROUPS.map((group) => ({
      ...group,
      items: group.items.filter((tabId) => {
        const tab = USER_SETTINGS_TAB_ITEMS.find((candidate) => candidate.id === tabId)
        if (!tab) return false
        const haystack = `${t(tab.compactKey)} ${t(tab.titleKey)}`.toLowerCase()
        return haystack.includes(normalizedQuery)
      }),
    })).filter((group) => group.items.length > 0)
  }, [normalizedQuery, t])

  return (
    <aside className="user-settings-sidebar" aria-label={t('userSettings.title')}>
      <div className="user-settings-sidebar__search">
        <div className="user-settings-sidebar__search-field">
          <Search size={14} className="user-settings-sidebar__search-icon" aria-hidden="true" />
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('userSettings.sidebar.searchPlaceholder')}
            aria-label={t('userSettings.sidebar.searchPlaceholder')}
            className="user-settings-sidebar__search-input"
          />
        </div>
      </div>

      <nav className="user-settings-sidebar__nav">
        {visibleGroups.map((group) => (
          <section key={group.titleKey} className="user-settings-sidebar__group">
            <p className="user-settings-sidebar__group-label">{t(group.titleKey)}</p>
            <div className="user-settings-sidebar__group-items">
              {group.items.map((tabId) => {
                const tab = USER_SETTINGS_TAB_ITEMS.find((candidate) => candidate.id === tabId)
                if (!tab) return null
                const Icon = tab.icon
                const isActive = activeTab === tab.id

                return (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => onSelectTab(tab.id)}
                    aria-current={isActive ? 'page' : undefined}
                    title={t(tab.titleKey)}
                    className={clsx(
                      'user-settings-sidebar__item',
                      isActive && 'user-settings-sidebar__item--active'
                    )}
                  >
                    <span className="user-settings-sidebar__item-icon">
                      <Icon size={16} />
                    </span>
                    <span className="user-settings-sidebar__item-label">{t(tab.compactKey)}</span>
                  </button>
                )
              })}
            </div>
          </section>
        ))}
        {visibleGroups.length === 0 ? (
          <p className="user-settings-sidebar__empty">{t('userSettings.sidebar.noResults')}</p>
        ) : null}
      </nav>

      {/* Pinned bottom row, as in the reference. There the label sits at the
          left edge with an external-link glyph on the right — no leading icon,
          unlike the nav rows. The reference sends this to an external API
          console; this build has no external console, so it is a shortcut to
          the env page, which owns API key management. It carries no active
          state on purpose: it is a shortcut, not a location, and the env row in
          the workspace group is the location. */}
      <div className="user-settings-sidebar__footer">
        <button
          type="button"
          onClick={() => onSelectTab('env')}
          title={t('userSettings.sidebar.apiKeys')}
          className="user-settings-sidebar__footer-item"
        >
          <span className="user-settings-sidebar__footer-label">{t('userSettings.sidebar.apiKeys')}</span>
          <ExternalLink size={13} className="user-settings-sidebar__footer-icon" aria-hidden="true" />
        </button>
      </div>
    </aside>
  )
}

export default UserSettingsDesktopSidebar
