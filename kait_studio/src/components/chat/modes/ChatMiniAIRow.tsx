import clsx from 'clsx'
import { ChevronRight, Loader2, Star, UserRound } from 'lucide-react'
import { memo } from 'react'

import { useTranslation } from '../../../locales'
import { AIIdentityAvatar } from '../../ui/AIIdentityAvatar'
import type { ChatMiniAIItemViewModel } from './ChatMiniAIControlSheet.types'

export interface ChatMiniAIRowProps {
  item: ChatMiniAIItemViewModel
  onSelect: () => void
  onOpenProfile?: () => void
  onToggleFavorite?: () => void
  favoriteToggleBusy?: boolean
}

/**
 * One picker row: identity, the AI's own role line, and its current state.
 *
 * The second line is the role the AI was named with ("Orchestrator"), not a
 * derived breadcrumb. The previous breadcrumb repeated the section header above
 * the row and printed internal namespace tokens ("Architecture / Design") in
 * English inside a Korean UI, which is what made the list read as noise.
 */
function ChatMiniAIRow({ item, onSelect, onOpenProfile, onToggleFavorite, favoriteToggleBusy = false }: ChatMiniAIRowProps) {
  const { t } = useTranslation()
  const metaLine = item.role || item.groupLabel || item.familyLabel

  return (
    <article className={clsx('chat-mini-ai-row group', item.isCurrent && 'chat-mini-ai-row--current')}>
      <button
        type="button"
        onClick={onSelect}
        className="chat-mini-ai-row__main min-w-0 text-left"
        aria-label={t('chatMini.aiControlSheet.list.openChatWith', { ai: item.name })}
      >
        <AIIdentityAvatar
          ai={item.ai}
          alt={item.name}
          size={44}
          className={clsx(
            'chat-mini-ai-avatar-well',
            item.isCurrent
              ? 'bg-[var(--kait-mobile-surface-icon-well-active)]'
              : 'bg-[var(--kait-mobile-surface-icon-well)]'
          )}
        />

        <span className="min-w-0 flex-1">
          <span className="flex min-w-0 items-center gap-1.5">
            <span className="truncate text-[14px] font-semibold text-ide-text">{item.name}</span>
            {item.isCurrent ? (
              <span className="chat-mini-ai-row__current-dot" aria-label={item.statusLabel} />
            ) : null}
          </span>
          <span className="mt-0.5 flex min-w-0 items-center gap-2 text-[11px] text-ide-muted">
            <span className="truncate font-medium">{metaLine}</span>
            <span aria-hidden="true">·</span>
            <span className={clsx('shrink-0', item.isCurrent ? 'text-ide-accent' : '')}>{item.statusLabel}</span>
          </span>
        </span>

        <span className="chat-mini-ai-row__enter" aria-hidden="true">
          <ChevronRight size={17} />
        </span>
      </button>

      <div className="chat-mini-ai-row__actions">
        {onToggleFavorite ? (
          <button
            type="button"
            onClick={onToggleFavorite}
            aria-label={item.isFavorite ? t('aiInstanceEditor.actions.favoriteRemove') : t('aiInstanceEditor.actions.favoriteAdd')}
            aria-pressed={item.isFavorite}
            title={item.isFavorite ? t('aiInstanceEditor.actions.favoriteRemove') : t('aiInstanceEditor.actions.favoriteAdd')}
            disabled={favoriteToggleBusy}
            className={clsx(
              'chat-mini-ai-inline-action',
              item.isFavorite ? 'chat-mini-ai-inline-action--favorite text-status-warning' : 'chat-mini-ai-inline-action--neutral text-ide-muted',
              favoriteToggleBusy && 'cursor-wait opacity-70'
            )}
          >
            {favoriteToggleBusy ? <Loader2 size={15} className="animate-spin" /> : <Star size={15} className={item.isFavorite ? 'fill-current' : ''} />}
          </button>
        ) : null}

        {onOpenProfile ? (
          <button
            type="button"
            onClick={onOpenProfile}
            aria-label={t('chatMini.aiControlSheet.list.openProfile')}
            title={t('chatMini.aiControlSheet.list.openProfile')}
            className="chat-mini-ai-inline-action chat-mini-ai-inline-action--neutral text-ide-muted"
          >
            <UserRound size={15} />
          </button>
        ) : null}
      </div>
    </article>
  )
}

export default memo(ChatMiniAIRow)
