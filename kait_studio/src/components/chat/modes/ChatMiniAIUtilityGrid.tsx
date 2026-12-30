import clsx from 'clsx'
import { ChevronRight } from 'lucide-react'
import { memo } from 'react'

import type { ChatMiniAIUtilityItem } from './ChatMiniAIControlSheet.types'

export interface ChatMiniAIUtilityGridProps {
  title: string
  items: ChatMiniAIUtilityItem[]
}

function ChatMiniAIUtilityGrid({ title, items }: ChatMiniAIUtilityGridProps) {
  return (
    <section aria-label={title} className="chat-mini-ai-utility-section">
      <div className="chat-mini-ai-utility-strip" role="list">
        {items.map((item) => {
          const interactive = Boolean(item.onClick) && !item.disabled
          const accessibilityLabel = [item.label, item.statusLabel, item.subtitle]
            .filter(Boolean)
            .join(' · ')

          return (
            <button
              key={item.id}
              type="button"
              role="listitem"
              data-tone={item.tone || 'muted'}
              data-disabled={interactive ? undefined : 'true'}
              onClick={interactive ? item.onClick : undefined}
              disabled={!interactive}
              title={item.subtitle || item.label}
              aria-label={accessibilityLabel}
              className={clsx(
                'chat-mini-ai-utility-button group inline-flex min-w-0 items-center text-left transition-colors',
                !interactive && 'chat-mini-ai-utility-button--disabled'
              )}
            >
              <span className="chat-mini-ai-utility-button__icon shrink-0" aria-hidden="true">
                {item.icon}
              </span>

              <span className="chat-mini-ai-utility-button__copy min-w-0 flex-1">
                <span className="chat-mini-ai-utility-button__label block truncate">
                  {item.label}
                </span>
                <span className="chat-mini-ai-utility-button__subtitle block truncate">
                  {item.subtitle}
                </span>
              </span>

              <span className="chat-mini-ai-utility-button__trail shrink-0" aria-hidden="true">
                {item.statusLabel ? (
                  <span className="chat-mini-ai-utility-button__status">
                    {item.statusLabel}
                  </span>
                ) : null}
                {interactive ? <ChevronRight size={14} className="chat-mini-ai-utility-button__chevron" /> : null}
              </span>
            </button>
          )
        })}
      </div>
    </section>
  )
}

export default memo(ChatMiniAIUtilityGrid)
