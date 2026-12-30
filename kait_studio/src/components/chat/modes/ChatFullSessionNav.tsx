import { memo, type ComponentType } from 'react'
import clsx from 'clsx'
import { useTranslation } from '../../../locales'
import { Bug, FolderKanban, MessageSquare, Plus, Search, Settings, ShieldCheck, Workflow } from 'lucide-react'

export interface ChatFullSessionNavProps {
  activeItem?: 'sessions' | 'triggers' | 'debug' | 'governance' | 'viewport'
  hasSession?: boolean
  debugActive?: boolean
  viewportActive?: boolean
  onNewSession: () => void
  onBrowseSessions: () => void
  onOpenTriggers?: () => void
  onToggleDebug?: () => void
  onOpenGovernance?: () => void
  onToggleViewport?: () => void
  className?: string
}

interface NavItemConfig {
  id: NonNullable<ChatFullSessionNavProps['activeItem']>
  label: string
  Icon: ComponentType<{ size?: number; className?: string }>
  active?: boolean
  disabled?: boolean
  onClick?: () => void
}

function ChatFullSessionNav({
  activeItem = 'sessions',
  hasSession = false,
  debugActive = false,
  viewportActive = false,
  onNewSession,
  onBrowseSessions,
  onOpenTriggers,
  onToggleDebug,
  onOpenGovernance,
  onToggleViewport,
  className,
}: ChatFullSessionNavProps) {
  const { t } = useTranslation()
  const items: NavItemConfig[] = [
    {
      id: 'sessions',
      label: t('chat.sessions'),
      Icon: MessageSquare,
      active: activeItem === 'sessions',
      onClick: onBrowseSessions,
    },
    {
      id: 'triggers',
      label: t('app.header.triggers'),
      Icon: Workflow,
      active: activeItem === 'triggers',
      onClick: onOpenTriggers,
    },
    {
      id: 'debug',
      label: t('chat.debug'),
      Icon: Bug,
      active: activeItem === 'debug' || debugActive,
      onClick: onToggleDebug,
    },
    {
      id: 'governance',
      label: t('chatGovernance.utility.label'),
      Icon: ShieldCheck,
      active: activeItem === 'governance',
      disabled: !hasSession,
      onClick: onOpenGovernance,
    },
    {
      id: 'viewport',
      label: t('app.header.viewport'),
      Icon: FolderKanban,
      active: activeItem === 'viewport' || viewportActive,
      onClick: onToggleViewport,
    },
  ]

  return (
    <nav
      className={clsx('flex w-11 shrink-0 flex-col items-center gap-1 border-r border-ide-border/60 bg-panel-bg/60 px-1.5 py-2', className)}
      aria-label={t('chat.workspaceNavigation')}
    >
      <button
        type="button"
        onClick={onNewSession}
        className="mb-1 flex h-8 w-8 items-center justify-center rounded-xl border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface)] text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--accent-palette-support-a-muted)]"
        title={t('chat.newChat')}
        aria-label={t('chat.newChat')}
      >
        <Plus size={14} />
      </button>

      {items.map(({ id, label, Icon, active, disabled, onClick }) => (
        <button
          key={id}
          type="button"
          onClick={onClick}
          disabled={disabled || !onClick}
          className={clsx(
            'relative flex h-8 w-8 items-center justify-center rounded-xl text-ide-muted transition-colors disabled:cursor-not-allowed disabled:opacity-35',
            active
              ? 'text-ide-accent ring-1'
              : 'hover:bg-panel-hover hover:text-ide-text'
          )}
          title={label}
          aria-label={label}
          aria-current={active ? 'page' : undefined}
        >
          {active ? (
            <span aria-hidden="true" className="absolute -left-1.5 top-1/2 h-4 w-0.5 -translate-y-1/2 rounded-full bg-ide-accent" />
          ) : null}
          <Icon size={14} />
        </button>
      ))}

      <div className="mt-auto flex flex-col items-center gap-1">
        <button
          type="button"
          onClick={onBrowseSessions}
          className="flex h-8 w-8 items-center justify-center rounded-xl text-ide-muted transition-colors hover:bg-panel-hover hover:text-ide-text"
          title={t('chat.searchSessions')}
          aria-label={t('chat.searchSessions')}
        >
          <Search size={14} />
        </button>
        <div
          className="flex h-8 w-8 items-center justify-center rounded-xl"
          title={t('chat.settingsInHeader')}
          aria-label={t('chat.settingsInHeader')}
        >
          <Settings size={14} />
        </div>
      </div>
    </nav>
  )
}

export default memo(ChatFullSessionNav)
