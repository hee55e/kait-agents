import { useTranslation } from '../../locales'
/**
 * SearchView - Global Search Panel
 *
 * Placeholder for global search functionality.
 * Will search across files, AI instances, processors, etc.
 */
import { memo, useState } from 'react'
import { Search, FileText, Bot, Cpu, Filter } from 'lucide-react'
import useStore from '../../stores/useStore'

// =============================================================================
// Types
// =============================================================================

// =============================================================================
// SearchView Component
// =============================================================================

/**
 * SearchView Component
 */
function SearchView() {
  const { t } = useTranslation()
  const sidebarOpen = useStore((state) => (state as any).sidebarOpen)
  const [searchQuery, setSearchQuery] = useState('')

  if (!sidebarOpen) return null

  return (
    <div
      className="panel-surface panel-surface-left flex flex-col h-full overflow-hidden"
    >
      {/* Header */}
      <div className="panel-chrome space-y-3 px-4 py-3">
        <h2 className="text-sm font-semibold text-ide-text">{t('sidebarPanel.search.title')}</h2>

        {/* Search input */}
        <div className="relative">
          <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
          <input
            type="text"
            placeholder={t('sidebarPanel.search.placeholder')}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="input-sm sidebar-search-input pl-9 w-full"
            autoFocus
          />
        </div>
      </div>

      {/* Search Results / Placeholder */}
      <div className="flex-1 overflow-y-auto scrollbar-thin">
        {!searchQuery ? (
          <div className="flex flex-col items-center justify-center h-full text-center px-4 text-ide-muted">
            <Search size={32} className="mb-3 opacity-30" />
            <div className="text-sm mb-2">{t('sidebarPanel.search.empty')}</div>
            <div className="text-xs space-y-1">
              <div className="flex items-center gap-2 justify-center">
                <FileText size={12} />
                <span>{t('sidebarPanel.search.files')}</span>
              </div>
              <div className="flex items-center gap-2 justify-center">
                <Bot size={12} />
                <span>{t('sidebarPanel.search.aiInstances')}</span>
              </div>
              <div className="flex items-center gap-2 justify-center">
                <Cpu size={12} />
                <span>{t('sidebarPanel.search.processors')}</span>
              </div>
              <div className="flex items-center gap-2 justify-center">
                <Filter size={12} />
                <span>{t('sidebarPanel.search.filters')}</span>
              </div>
            </div>
          </div>
        ) : (
          <div className="p-4 text-center text-ide-muted">
            <div className="text-sm mb-2">{t('sidebarPanel.search.comingSoon')}</div>
            <div className="text-xs">
              {t('sidebarPanel.search.unavailable')}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(SearchView)
