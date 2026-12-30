import clsx from 'clsx'
import { memo } from 'react'

import { useTranslation } from '../../../locales'
import type { ChatMiniAITaxonomyOption } from './ChatMiniAIControlSheet.types'

export interface ChatMiniAITaxonomyNavigatorProps {
  rootOptions: ChatMiniAITaxonomyOption[]
  activeRootId: string
  onRootChange: (rootId: string) => void
  sectionOptions: ChatMiniAITaxonomyOption[]
  activeSectionId: string | null
  onSectionChange: (sectionId: string | null) => void
}

type ChipVariant = 'scope' | 'category' | 'branch'

function Chip({
  label,
  count,
  active,
  onClick,
  variant = 'scope',
}: {
  label: string
  count: number
  active: boolean
  onClick: () => void
  variant?: ChipVariant
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={clsx(
        'chat-mini-ai-chip inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full border px-2.5 py-1.5 text-[10px] transition-colors',
        variant !== 'scope' && 'chat-mini-ai-chip--taxonomy',
        active
          ? 'chat-mini-ai-chip--active chat-mini-tone-selection-active font-semibold text-ide-accent'
          : 'font-medium text-ide-muted hover:text-ide-text'
      )}
    >
      <span className="whitespace-nowrap">{label}</span>
      <span className={clsx('shrink-0 rounded-full px-1.5 py-0.5 text-[10px] leading-none', active ? 'text-ide-accent' : 'bg-black/6 text-ide-muted')}>
        {count}
      </span>
    </button>
  )
}

/**
 * Two rails, each with one job.
 *
 * The first rail is the whole navigation: 전체, 즐겨찾기, then the chat-facing
 * families. The second rail exists only for a family that genuinely splits into
 * several populated groups — the caller passes an empty array otherwise, so a
 * family of single-member subgroups never grows a row of one-result chips.
 */
function ChatMiniAITaxonomyNavigator({
  rootOptions,
  activeRootId,
  onRootChange,
  sectionOptions,
  activeSectionId,
  onSectionChange,
}: ChatMiniAITaxonomyNavigatorProps) {
  const { t } = useTranslation()
  const activeRootOption = rootOptions.find((option) => option.id === activeRootId) || null
  const showGroups = sectionOptions.length > 0 && activeRootOption !== null

  return (
    <section className="chat-mini-ai-taxonomy" aria-label={t('chatMini.aiControlSheet.taxonomy.categoryLabel')}>
      <div className="chat-mini-ai-taxonomy__rail flex gap-1.5 overflow-x-auto pb-1 [scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden">
        {rootOptions.map((option) => (
          <Chip
            key={option.id}
            label={option.label}
            count={option.count}
            active={option.id === activeRootId}
            onClick={() => onRootChange(option.id)}
            variant={option.id === 'all' || option.id === 'favorites' ? 'scope' : 'category'}
          />
        ))}
      </div>

      {showGroups ? (
        <div className="chat-mini-ai-taxonomy__branch mt-1.5">
          <span className="sr-only">
            {t('chatMini.aiControlSheet.taxonomy.subcategoryOf', { root: activeRootOption.label })}
          </span>
          <div className="flex gap-1.5 overflow-x-auto pb-1 [scrollbar-width:none] [-ms-overflow-style:none] [&::-webkit-scrollbar]:hidden">
            <Chip
              label={t('chatMini.aiControlSheet.taxonomy.allInRoot', { root: activeRootOption.label })}
              count={activeRootOption.count}
              active={!activeSectionId}
              onClick={() => onSectionChange(null)}
              variant="branch"
            />
            {sectionOptions.map((option) => (
              <Chip
                key={option.id}
                label={option.label}
                count={option.count}
                active={option.id === activeSectionId}
                onClick={() => onSectionChange(option.id)}
                variant="branch"
              />
            ))}
          </div>
        </div>
      ) : null}
    </section>
  )
}

export default memo(ChatMiniAITaxonomyNavigator)
