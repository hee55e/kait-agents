import { MessageCircle, PanelsTopLeft, PictureInPicture2 } from 'lucide-react'
import { memo } from 'react'

import { useTranslation } from '../../../locales'

type MainSurface = 'chat' | 'viewport'

interface MiniViewportMobileNavigationProps {
  activeSurface: MainSurface
  viewportCount: number
  showPipControl: boolean
  pipVisible: boolean
  onOpenChat: () => void
  onOpenViewport: () => void
  onTogglePip: () => void
}

function MiniViewportMobileNavigation({
  activeSurface,
  viewportCount,
  showPipControl,
  pipVisible,
  onOpenChat,
  onOpenViewport,
  onTogglePip,
}: MiniViewportMobileNavigationProps) {
  const { t } = useTranslation()

  return (
    <nav
      data-testid="mini-viewport-mobile-navigation"
      className="mx-1 mb-1 flex shrink-0 items-center gap-1 rounded-[18px] border border-ide-border/70 bg-[var(--color-base)] p-1 panel-theme-stable"
      aria-label={t('chatMini.viewport.navigationLabel')}
    >
      <div className="grid min-w-0 flex-1 grid-cols-2 gap-1" role="group">
        <button
          type="button"
          onClick={onOpenChat}
          aria-label={t('chatMini.viewport.openChat')}
          aria-pressed={activeSurface === 'chat'}
          className={[
            'flex min-h-10 min-w-0 items-center justify-center gap-2 rounded-[14px] px-3 text-xs font-medium transition-colors',
            activeSurface === 'chat'
              ? 'bg-[var(--color-mantle)] text-ide-text'
              : 'text-ide-muted hover:bg-[var(--color-mantle)] hover:text-ide-text',
          ].join(' ')}
        >
          <MessageCircle size={15} aria-hidden="true" />
          <span className="truncate">{t('chatMini.viewport.chatSurface')}</span>
        </button>

        <button
          type="button"
          onClick={onOpenViewport}
          aria-label={t('chatMini.viewport.openViewport')}
          aria-pressed={activeSurface === 'viewport'}
          className={[
            'flex min-h-10 min-w-0 items-center justify-center gap-2 rounded-[14px] px-3 text-xs font-medium transition-colors',
            activeSurface === 'viewport'
              ? 'bg-[var(--color-mantle)] text-ide-text'
              : 'text-ide-muted hover:bg-[var(--color-mantle)] hover:text-ide-text',
          ].join(' ')}
        >
          <PanelsTopLeft size={15} aria-hidden="true" />
          <span className="min-w-0 truncate">{t('chatMini.viewport.viewportSurface')}</span>
          <span className="shrink-0 rounded-full bg-ide-accent/10 px-1.5 py-0.5 text-[10px] text-ide-accent">
            {viewportCount}
          </span>
        </button>
      </div>

      {showPipControl ? (
        <button
          type="button"
          onClick={onTogglePip}
          aria-label={pipVisible ? t('chatMini.viewport.hidePip') : t('chatMini.viewport.showPip')}
          aria-pressed={pipVisible}
          className={[
            'inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-[14px] border transition-colors',
            pipVisible
              ? 'border-ide-accent/35 bg-ide-accent/10 text-ide-accent'
              : 'border-transparent text-ide-muted hover:bg-[var(--color-mantle)] hover:text-ide-text',
          ].join(' ')}
        >
          <PictureInPicture2 size={16} aria-hidden="true" />
        </button>
      ) : null}
    </nav>
  )
}

export default memo(MiniViewportMobileNavigation)
