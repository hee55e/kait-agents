import clsx from 'clsx'
import { memo } from 'react'

export interface ChatMiniConversationFilterOption {
  id: string
  label: string
  count: number
}

export interface ChatMiniConversationFiltersProps {
  label: string
  options: ChatMiniConversationFilterOption[]
  activeOptionId: string
  onChange: (optionId: string) => void
}

function ChatMiniConversationFilters({
  label,
  options,
  activeOptionId,
  onChange,
}: ChatMiniConversationFiltersProps) {
  if (options.length === 0) return null

  return (
    <div className="flex min-w-0 items-center gap-2">
      <span className="shrink-0 text-[11px] font-semibold uppercase tracking-[0.14em] text-ide-muted">
        {label}
      </span>

      <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto pb-1 [-ms-overflow-style:none] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {options.map((option) => {
          const active = option.id === activeOptionId

          return (
            <button
              key={option.id}
              type="button"
              onClick={() => onChange(option.id)}
              className={clsx(
                'chat-mini-ai-chip inline-flex shrink-0 items-center gap-1.5 rounded-full border px-3 py-1.5 text-[11px] font-medium transition-colors',
                active
                  ? 'chat-mini-ai-chip--active text-ide-accent'
                  : 'text-ide-muted hover:text-ide-text'
              )}
              aria-pressed={active}
            >
              <span>{option.label}</span>
              <span
                className={clsx(
                  'chat-mini-ai-tag inline-flex min-w-[1.15rem] items-center justify-center rounded-full px-1.5 py-0.5 text-[10px] leading-none',
                  active
                    ? 'chat-mini-ai-tag--active text-ide-accent'
                    : 'chat-mini-ai-tag--neutral text-ide-muted'
                )}
              >
                {option.count}
              </span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

export default memo(ChatMiniConversationFilters)
