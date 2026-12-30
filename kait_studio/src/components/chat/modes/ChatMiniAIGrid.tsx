import { memo } from 'react'
import type { ChatMiniAISectionViewModel } from './ChatMiniAIControlSheet.types'
import ChatMiniAIRow from './ChatMiniAIRow'

export interface ChatMiniAIGridProps {
  sections: ChatMiniAISectionViewModel[]
  onSelectAI: (aiId: string) => void
  onOpenProfile?: (aiId: string) => void
  onToggleFavorite?: (aiId: string) => void
  favoritePendingIds?: ReadonlySet<string>
  emptyTitle: string
  emptyDescription: string
}

function ChatMiniAIGrid({
  sections,
  onSelectAI,
  onOpenProfile,
  onToggleFavorite,
  favoritePendingIds,
  emptyTitle,
  emptyDescription,
}: ChatMiniAIGridProps) {
  if (sections.length === 0) {
    return (
      <div className="chat-mini-ai-group rounded-[24px] px-4 py-7 text-center">
        <p className="text-sm font-semibold text-ide-text">{emptyTitle}</p>
        <p className="mt-2 text-[11px] leading-5 text-ide-muted">{emptyDescription}</p>
      </div>
    )
  }

  return (
    <div className="chat-mini-ai-list space-y-3">
      {sections.map((section) => (
        <section key={section.id} className="space-y-1.5">
          <div className="flex items-center gap-2 px-1">
            <h4 className="truncate text-[10px] font-semibold uppercase tracking-[0.12em] text-ide-muted">
              {section.label}
            </h4>
            <span className="text-[10px] text-ide-muted">{section.count}</span>
          </div>

          <div className="chat-mini-ai-group overflow-hidden rounded-[20px] divide-y divide-[var(--kait-mobile-divider)]">
            {section.items.map((item) => (
              <ChatMiniAIRow
                key={item.aiId}
                item={item}
                onSelect={() => onSelectAI(item.aiId)}
                onOpenProfile={onOpenProfile ? () => onOpenProfile(item.aiId) : undefined}
                onToggleFavorite={onToggleFavorite ? () => onToggleFavorite(item.aiId) : undefined}
                favoriteToggleBusy={favoritePendingIds?.has(item.aiId) === true}
              />
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}

export default memo(ChatMiniAIGrid)
