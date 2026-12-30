import { memo, type MouseEvent as ReactMouseEvent } from 'react'
import clsx from 'clsx'
import { useTranslation } from '../../../locales'
import { Pencil, Pin, PinOff, Trash2 } from 'lucide-react'

import SessionNameEditor from '../SessionNameEditor'
import SessionSubscriptionIndicators from '../SessionSubscriptionIndicators'
import type { Session } from '../core/types'
import type { SessionSubscriptionSummary } from '../utils/sessionSubscriptions'

export interface ChatFullSessionSidebarRowProps {
  session: Session
  sessionIndex: number
  rowItemHeight: number
  rowHeight: number
  rowGap: number
  isVirtualized: boolean
  isActive: boolean
  isEditing: boolean
  saving: boolean
  subscription: SessionSubscriptionSummary | null
  showStatusLabel: boolean
  displayMessageCount: number | null
  onSelectSession: (session: Session) => void
  onStartRename: (session: Session) => void
  onSubmitRename: (sessionId: string, nextName: string) => void | Promise<void>
  onCancelRename: () => void
  onDeleteSession: (sessionId: string) => void
  onTogglePinSession?: (sessionId: string, pinned: boolean) => void | Promise<void>
}

function ChatFullSessionSidebarRow({
  session,
  sessionIndex,
  rowItemHeight,
  rowHeight,
  rowGap,
  isVirtualized,
  isActive,
  isEditing,
  saving,
  subscription,
  showStatusLabel,
  displayMessageCount,
  onSelectSession,
  onStartRename,
  onSubmitRename,
  onCancelRename,
  onDeleteSession,
  onTogglePinSession,
}: ChatFullSessionSidebarRowProps) {
  const { t } = useTranslation()
  const isPinned = Boolean(session.is_pinned)
  return (
    <div
      className={clsx(isVirtualized ? 'absolute left-0 right-0' : 'relative')}
      style={isVirtualized
        ? {
            top: sessionIndex * rowItemHeight,
            height: rowItemHeight,
            paddingBottom: rowGap,
          }
        : {
            paddingBottom: rowGap,
          }}
    >
      <div
        className={clsx(
          'group overlay-anchor overlay-anchor--interactive relative flex gap-2 rounded-lg px-2.5 py-1.5 text-sm transition-colors duration-150',
          isEditing ? 'items-start cursor-default' : 'items-center cursor-pointer',
          isVirtualized ? 'h-full' : 'min-h-[48px]',
          isActive
            ? 'bg-[var(--accent-palette-surface)] text-ide-text'
            : 'text-ide-muted hover:bg-[var(--bg-hover)] hover:text-ide-text'
        )}
        style={isVirtualized ? undefined : { minHeight: rowHeight }}
        onClick={() => {
          if (isEditing) return
          onSelectSession(session)
        }}
        data-active={isActive ? 'true' : 'false'}
      >
        <span
          aria-hidden="true"
          className={clsx(
            'absolute left-1.5 top-1/2 h-5 w-0.5 -translate-y-1/2 rounded-full transition-opacity duration-150',
            isActive ? 'bg-[var(--control-border-active)] opacity-100' : 'opacity-0 group-hover:opacity-50'
          )}
        />

        <div className={clsx(
          'min-w-0 flex-1 pl-1.5',
          !isEditing && (isActive ? 'pr-14' : 'pr-1'),
          isEditing && 'pr-2',
        )}>
          {isEditing ? (
            <SessionNameEditor
              initialValue={(session.name || t('chat.newChat')).trim()}
              saving={saving}
              onSubmit={(nextName) => {
                void onSubmitRename(session.session_id, nextName)
              }}
              onCancel={onCancelRename}
            />
          ) : (
            <>
              <div className={clsx('truncate pr-2 text-[13px] leading-5', isActive ? 'font-semibold text-ide-text' : 'font-medium')}>
                {isPinned ? (
                  <Pin
                    size={11}
                    aria-label={t('chat.pinnedSession')}
                    className="mr-1 inline-block shrink-0 align-[-1px] text-[var(--accent-palette-tag-fg)]"
                  />
                ) : null}
                {session.name || t('chat.unnamedChat', { count: displayMessageCount || 0 })}
              </div>
              <div className={clsx('truncate text-[10.5px] leading-4', isActive ? 'text-[var(--accent-palette-tag-fg)]' : 'text-ide-muted')}>
                {displayMessageCount !== null
                  ? t('chat.sessionSelector.messageCount', { count: displayMessageCount })
                  : t('chat.sessionSelector.savedConversation')}
              </div>
            </>
          )}
        </div>

        {!isEditing ? (
          <div className="relative mr-1 flex h-6 shrink-0 items-center justify-end">
            <SessionSubscriptionIndicators
              subscription={subscription}
              showStatusLabel={showStatusLabel}
              presentation="quiet"
            />
            <div
              className={clsx(
                'overlay-rail overlay-rail--end rounded-lg bg-panel-bg/90',
                isActive ? 'overlay-reveal--visible' : 'overlay-reveal',
              )}
              style={{ right: subscription ? 'calc(100% + 0.5rem)' : 0 }}
            >
              {onTogglePinSession ? (
                <button
                  type="button"
                  onClick={(e: ReactMouseEvent<HTMLButtonElement>) => {
                    e.stopPropagation()
                    void onTogglePinSession(session.session_id, !isPinned)
                  }}
                  className={clsx(
                    'chat-mini-ai-inline-action btn-icon-sm',
                    isPinned ? 'text-[var(--accent-palette-tag-fg)]' : 'chat-mini-ai-inline-action--neutral text-ide-muted hover:text-ide-accent'
                  )}
                  title={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
                  aria-label={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
                  aria-pressed={isPinned}
                >
                  {isPinned ? <PinOff size={12} /> : <Pin size={12} />}
                </button>
              ) : null}
              <button
                type="button"
                onClick={(e: ReactMouseEvent<HTMLButtonElement>) => {
                  e.stopPropagation()
                  onStartRename(session)
                }}
                className="chat-mini-ai-inline-action chat-mini-ai-inline-action--neutral btn-icon-sm text-ide-muted hover:text-ide-accent"
                title={t('chat.renameSession')}
              >
                <Pencil size={12} />
              </button>
              <button
                type="button"
                onClick={(e: ReactMouseEvent<HTMLButtonElement>) => {
                  e.stopPropagation()
                  onDeleteSession(session.session_id)
                }}
                className="chat-mini-ai-inline-action chat-mini-ai-inline-action--favorite btn-icon-sm text-status-error"
                title={t('common.delete')}
              >
                <Trash2 size={12} />
              </button>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  )
}

export default memo(ChatFullSessionSidebarRow, (prevProps, nextProps) => (
  prevProps.session === nextProps.session &&
  prevProps.sessionIndex === nextProps.sessionIndex &&
  prevProps.rowItemHeight === nextProps.rowItemHeight &&
  prevProps.rowHeight === nextProps.rowHeight &&
  prevProps.rowGap === nextProps.rowGap &&
  prevProps.isVirtualized === nextProps.isVirtualized &&
  prevProps.isActive === nextProps.isActive &&
  prevProps.isEditing === nextProps.isEditing &&
  prevProps.saving === nextProps.saving &&
  prevProps.subscription === nextProps.subscription &&
  prevProps.showStatusLabel === nextProps.showStatusLabel &&
  prevProps.displayMessageCount === nextProps.displayMessageCount &&
  prevProps.onSelectSession === nextProps.onSelectSession &&
  prevProps.onStartRename === nextProps.onStartRename &&
  prevProps.onSubmitRename === nextProps.onSubmitRename &&
  prevProps.onCancelRename === nextProps.onCancelRename &&
  prevProps.onDeleteSession === nextProps.onDeleteSession &&
  prevProps.onTogglePinSession === nextProps.onTogglePinSession
))
