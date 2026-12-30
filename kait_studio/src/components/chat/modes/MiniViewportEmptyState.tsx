import { AppWindow, GitBranch, Globe } from 'lucide-react'
import { memo, type ElementType } from 'react'

import { useTranslation } from '../../../locales'
import { MINI_VIEWPORT_EMPTY_STATE_CLASS } from './miniViewportSurface'

type QuickViewportType = 'graph' | 'browser' | 'app'

interface QuickViewportAction {
  type: QuickViewportType
  labelKey: 'chatMini.viewport.createGraph' | 'chatMini.viewport.createBrowser' | 'chatMini.viewport.createApp'
  icon: ElementType
}

const QUICK_VIEWPORT_ACTIONS: QuickViewportAction[] = [
  { type: 'graph', labelKey: 'chatMini.viewport.createGraph', icon: GitBranch },
  { type: 'browser', labelKey: 'chatMini.viewport.createBrowser', icon: Globe },
  { type: 'app', labelKey: 'chatMini.viewport.createApp', icon: AppWindow },
]

interface MiniViewportEmptyStateProps {
  onCreateViewport: (viewportType: QuickViewportType) => void
}

function MiniViewportEmptyState({ onCreateViewport }: MiniViewportEmptyStateProps) {
  const { t } = useTranslation()

  return (
    <div className={`${MINI_VIEWPORT_EMPTY_STATE_CLASS} rounded-[26px]`} data-testid="mini-viewport-empty-state">
      <div className="w-full max-w-sm">
        <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-full text-ide-accent">
          <AppWindow size={20} aria-hidden="true" />
        </div>
        <div className="text-sm font-semibold text-ide-text">{t('chatMini.viewport.emptyTitle')}</div>
        <div className="mt-2 text-xs leading-5 text-ide-muted">{t('chatMini.viewport.emptySubtitle')}</div>

        <div className="mt-4 grid grid-cols-1 gap-2 min-[360px]:grid-cols-3">
          {QUICK_VIEWPORT_ACTIONS.map((action) => {
            const Icon = action.icon
            return (
              <button
                key={action.type}
                type="button"
                onClick={() => onCreateViewport(action.type)}
                className="flex min-h-11 items-center justify-center gap-2 rounded-[14px] border border-ide-border/70 bg-[var(--color-base)] px-3 text-xs font-medium text-ide-text transition-colors hover:bg-[var(--color-mantle)]"
              >
                <Icon size={15} className="shrink-0 text-ide-accent" aria-hidden="true" />
                <span className="truncate">{t(action.labelKey)}</span>
              </button>
            )
          })}
        </div>
      </div>
    </div>
  )
}

export default memo(MiniViewportEmptyState)
