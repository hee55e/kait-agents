import { memo, type ChangeEvent, type RefObject } from 'react'
import clsx from 'clsx'
import { useTranslation } from '../../../locales'
import { Check, ChevronDown, Loader2, Search } from 'lucide-react'

import { AIIdentityAvatar } from '../../ui/AIIdentityAvatar'

export interface ChatFullAIInstance {
  ai_instance_id?: string
  name?: string
  description?: string
  profile_image_url?: string | null
  cognitive_pipeline?: unknown
  [key: string]: unknown
}

export interface ChatFullAIIdentityPickerProps {
  aiPickerRef: RefObject<HTMLDivElement | null>
  open: boolean
  loading: boolean
  searchQuery: string
  currentAI: ChatFullAIInstance | null
  ownerName: string
  ownerAIInstanceId?: string | null
  ownerDescription: string
  ownerProfileImageUrl: string | null
  ownerExplicit?: boolean
  hasOwnerMismatch?: boolean
  filteredAIInstances: ChatFullAIInstance[]
  onToggleOpen: () => void
  onSearchQueryChange: (value: string) => void
  onSelectAI: (targetAI: ChatFullAIInstance) => void | Promise<void>
}

function ChatFullAIIdentityPicker({
  aiPickerRef,
  open,
  loading,
  searchQuery,
  currentAI,
  ownerName,
  ownerAIInstanceId,
  ownerDescription,
  ownerProfileImageUrl,
  ownerExplicit = false,
  hasOwnerMismatch = false,
  filteredAIInstances,
  onToggleOpen,
  onSearchQueryChange,
  onSelectAI,
}: ChatFullAIIdentityPickerProps) {
  const { t } = useTranslation()
  const statusLabel = hasOwnerMismatch
    ? t('chat.aiPicker.sessionOwnerContext', { name: currentAI?.name || 'AI' })
    : ownerExplicit
      ? t('chat.aiPicker.sessionOwner')
      : t('aiExplorer.grid.actions.currentAi')
  const helperLabel = ownerDescription || statusLabel

  return (
    <div ref={aiPickerRef} className="min-w-0">
      <button
        type="button"
        onClick={onToggleOpen}
        className="group flex h-10 min-w-0 max-w-[34rem] items-center gap-2 rounded-xl border border-transparent px-2 pr-2.5 text-left transition-colors hover:border-ide-border/70 hover:bg-panel-hover"
        title={t('chat.aiPicker.switchAi')}
        aria-label={t('chat.aiPicker.switchAi')}
        aria-expanded={open}
      >
        <AIIdentityAvatar
          aiInstanceId={ownerAIInstanceId}
          profileImageUrl={ownerProfileImageUrl}
          alt={ownerName}
          size={28}
        />

        <div className="min-w-0 flex-1 leading-tight">
          <div className="flex min-w-0 items-center gap-2">
            <span className="truncate text-sm font-semibold text-ide-text">
              {ownerName}
            </span>
            <span
              className={clsx(
                'hidden shrink-0 rounded-full px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-[0.08em] sm:inline-flex',
                hasOwnerMismatch
                  ? 'bg-amber-500/10 text-amber-700 ring-1 ring-amber-500/20'
                  : 'text-ide-accent ring-1'
              )}
            >
              {hasOwnerMismatch ? t('chat.aiPicker.owner') : t('chat.aiPicker.current')}
            </span>
          </div>
          <div className="truncate text-[10.5px] leading-4 text-ide-muted">
            {helperLabel}
          </div>
        </div>

        <ChevronDown
          size={14}
          className={clsx('shrink-0 text-ide-muted transition-transform group-hover:text-ide-text', open && 'rotate-180')}
        />
      </button>

      {open && (
        <div className="chat-full-ai-picker-popover overflow-hidden rounded-2xl">
          <div className="px-3 py-3">
            <div className="mb-2 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="text-xs font-semibold text-ide-text">{t('chat.aiPicker.switchContext')}</div>
                <div className="truncate text-[10.5px] text-ide-muted">{t('chat.aiPicker.currentName', { name: currentAI?.name || ownerName })}</div>
              </div>
              <span className="rounded-full px-2 py-1 text-[10px] font-semibold text-ide-accent ring-1">
                {filteredAIInstances.length}
              </span>
            </div>
            <div className="relative">
              <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e: ChangeEvent<HTMLInputElement>) => onSearchQueryChange(e.target.value)}
                placeholder={t('chat.aiPicker.searchPlaceholder')}
                className="h-9 w-full rounded-xl border border-ide-border pl-9 pr-3 text-sm text-ide-text placeholder:text-ide-muted focus:outline-none"
                style={{ backgroundColor: 'var(--bg-tertiary)' }}
              />
            </div>
          </div>

          <div className="chat-full-ai-picker-list overflow-y-auto p-2">
            {loading && (
              <div className="flex items-center justify-center py-5 text-ide-muted">
                <Loader2 size={16} className="loading-spinner" />
              </div>
            )}

            {!loading && filteredAIInstances.length === 0 && (
              <div className="px-3 py-5 text-center text-xs text-ide-muted">
                {searchQuery ? t('chatMini.aiControlSheet.list.emptySearchTitle') : t('chatMini.aiControlSheet.list.emptyTitle')}
              </div>
            )}

            {!loading && filteredAIInstances.map((item) => {
              const isActive = Boolean(item.ai_instance_id && item.ai_instance_id === currentAI?.ai_instance_id)
              const itemDescription = typeof item.description === 'string' ? item.description.trim() : ''

              return (
                <button
                  key={item.ai_instance_id || item.name}
                  type="button"
                  aria-current={isActive ? true : undefined}
                  onClick={() => void onSelectAI(item)}
                  className={clsx(
                    'mb-1 w-full rounded-xl border px-3 py-2.5 text-left transition-colors last:mb-0',
                    isActive
                      ? 'border-ide-accent/35 text-ide-text'
                      : 'border-transparent bg-transparent text-ide-text hover:border-ide-border hover:bg-panel-hover'
                  )}
                >
                  <div className="flex items-start gap-3">
                    <AIIdentityAvatar
                      ai={item}
                      alt={item.name || 'AI'}
                      size={32}
                      className="mt-0.5"
                    />

                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <span className="truncate text-sm font-medium text-ide-text">
                          {item.name || 'Unnamed AI'}
                        </span>
                        {isActive && (
                          <span className="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-ide-accent">
                            {t('chat.aiPicker.current')}
                          </span>
                        )}
                      </div>
                      {itemDescription && (
                        <p className={clsx('mt-1 line-clamp-2 text-xs leading-5', isActive ? '' : 'text-ide-muted')}>
                          {itemDescription}
                        </p>
                      )}
                    </div>

                    {isActive && <Check size={14} className="mt-1 shrink-0 text-ide-accent" />}
                  </div>
                </button>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

export default memo(ChatFullAIIdentityPicker)
