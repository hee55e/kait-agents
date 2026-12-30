import { ArrowUpDown, Search, X } from 'lucide-react'
import { memo, type ChangeEvent } from 'react'

import type { ChatMiniAISortMode } from './ChatMiniAIControlSheet.types'

export interface ChatMiniAISortOption {
  id: ChatMiniAISortMode
  label: string
}

export interface ChatMiniAISearchBarProps {
  searchValue: string
  searchPlaceholder: string
  onSearchChange: (value: string) => void
  onSearchClear: () => void
  sortMode: ChatMiniAISortMode
  sortOptions: ChatMiniAISortOption[]
  onSortChange: (mode: ChatMiniAISortMode) => void
  stickyTopClassName?: string
}

function ChatMiniAISearchBar({
  searchValue,
  searchPlaceholder,
  onSearchChange,
  onSearchClear,
  sortMode,
  sortOptions,
  onSortChange,
  stickyTopClassName = 'top-0',
}: ChatMiniAISearchBarProps) {
  return (
    <div className="-mx-3 px-3 pt-1">
      <div className={`chat-mini-ai-search-card focus-owner-shell chat-mini-tone-subsurface sticky z-20 isolate mb-1.5 flex items-center gap-2 rounded-[18px] px-3 py-2 ${stickyTopClassName}`}>
        <Search size={15} className="shrink-0 text-ide-muted" />
        <input
          type="text"
          inputMode="search"
          enterKeyHint="search"
          autoCapitalize="off"
          autoCorrect="off"
          autoComplete="off"
          spellCheck={false}
          value={searchValue}
          onChange={(event: ChangeEvent<HTMLInputElement>) => onSearchChange(event.target.value)}
          placeholder={searchPlaceholder}
          className="chat-mini-ai-search-input focus-owner-input h-7 min-w-0 flex-1 bg-transparent text-[13px] text-ide-text outline-none placeholder:text-ide-muted"
        />
        {searchValue ? (
          <button
            type="button"
            onClick={onSearchClear}
            aria-label={searchPlaceholder}
            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-ide-muted transition-colors hover:bg-[var(--kait-mobile-surface-chip)] hover:text-ide-text"
          >
            <X size={13} />
          </button>
        ) : null}
        <label className="chat-mini-ai-sort-control relative inline-flex h-8 shrink-0 items-center gap-1 rounded-full px-2.5 text-[10px] font-semibold text-ide-muted">
          <ArrowUpDown size={12} aria-hidden="true" />
          <select
            value={sortMode}
            onChange={(event) => onSortChange(event.target.value as ChatMiniAISortMode)}
            aria-label={sortOptions.find((option) => option.id === sortMode)?.label || searchPlaceholder}
            className="max-w-[4.75rem] appearance-none bg-transparent pr-1 text-inherit outline-none"
          >
            {sortOptions.map((option) => (
              <option key={option.id} value={option.id}>{option.label}</option>
            ))}
          </select>
        </label>
      </div>
    </div>
  )
}

export default memo(ChatMiniAISearchBar)
