import clsx from 'clsx'
import { Bot, ChevronRight, Pencil } from 'lucide-react'
import { memo } from 'react'

import { useTranslation } from '../../../locales'
import { Avatar } from '../../ui/Avatar'
import { AIIdentityAvatar } from '../../ui/AIIdentityAvatar'
import type { ChatMiniAIItemViewModel } from './ChatMiniAIControlSheet.types'

export interface ChatMiniAICurrentHeroProps {
  currentAI: ChatMiniAIItemViewModel | null
  onOpenAIProfile?: () => void
  onOpenAIChat?: () => void
}

function ChatMiniAICurrentHero({
  currentAI,
  onOpenAIProfile,
  onOpenAIChat,
}: ChatMiniAICurrentHeroProps) {
  const { t } = useTranslation()
  // The hero's meta line is the AI's own role, then its chat-facing family.
  const metaLabel = [currentAI?.role, currentAI?.familyLabel].filter(Boolean).join(' · ')
  const resolvedMetaLabel = metaLabel || t('chatMini.aiControlSheet.hero.emptySubtitle')

  return (
    <section>
      <div className="chat-mini-ai-hero chat-mini-tone-card rounded-[18px] px-3 py-2.5">
        <div className="flex items-center gap-2.5">
          {currentAI ? (
            <AIIdentityAvatar
              ai={currentAI.ai}
              alt={currentAI.name}
              size="md"
              className="chat-mini-ai-avatar-well bg-[var(--kait-mobile-surface-icon-well-active)]"
            />
          ) : (
            <Avatar
              alt={t('chatMini.aiControlSheet.hero.emptyTitle')}
              size="md"
              fallback={<Bot size={18} />}
              containerClassName="chat-mini-ai-avatar-well border border-transparent bg-[var(--kait-mobile-surface-icon-well)] text-ide-muted"
            />
          )}

          <div className="min-w-0 flex-1">
            <span className="block text-[9px] font-semibold uppercase tracking-[0.14em] text-ide-muted">
              {t('chatMini.aiControlSheet.hero.eyebrow')}
            </span>
            <div className="mt-0.5 flex min-w-0 items-center gap-2">
              <h2 className="truncate text-[14px] font-semibold leading-5 text-ide-text">
                {currentAI?.name || t('chatMini.aiControlSheet.hero.emptyTitle')}
              </h2>
              {currentAI ? <span className="chat-mini-ai-row__current-dot" aria-label={currentAI.statusLabel} /> : null}
            </div>
            <p className="truncate text-[10px] leading-4 text-ide-muted">{resolvedMetaLabel}</p>
          </div>

          <div className="chat-mini-ai-hero__actions flex shrink-0 items-center gap-1">
            <button
              type="button"
              onClick={onOpenAIProfile}
              disabled={!currentAI || !onOpenAIProfile}
              aria-label={t('chatMini.aiControlSheet.hero.editAction')}
              title={t('chatMini.aiControlSheet.hero.editAction')}
              className={clsx(
                'chat-mini-ai-inline-action chat-mini-tone-palette-trigger inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-colors',
                currentAI && onOpenAIProfile
                  ? 'chat-mini-ai-inline-action--neutral text-ide-text'
                  : 'cursor-default chat-mini-ai-inline-action--neutral text-ide-muted opacity-70'
              )}
            >
              <Pencil size={15} />
            </button>

            <button
              type="button"
              onClick={onOpenAIChat}
              disabled={!onOpenAIChat}
              aria-label={t('chatMini.aiControlSheet.hero.openChatAction')}
              title={t('chatMini.aiControlSheet.hero.openChatAction')}
              className={clsx(
                'chat-mini-ai-inline-action chat-mini-tone-palette-trigger inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-colors',
                onOpenAIChat
                  ? 'chat-mini-ai-inline-action--neutral text-ide-text'
                  : 'cursor-default chat-mini-ai-inline-action--neutral text-ide-muted opacity-70'
              )}
            >
              <ChevronRight size={16} />
            </button>
          </div>
        </div>
      </div>
    </section>
  )
}

export default memo(ChatMiniAICurrentHero)
