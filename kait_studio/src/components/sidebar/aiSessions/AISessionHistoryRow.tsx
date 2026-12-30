import clsx from 'clsx'
import { Clock3, Pencil, Pin, PinOff, Trash2 } from 'lucide-react'
import { memo, type MouseEvent } from 'react'

import { useTranslation } from '../../../locales'
import SessionNameEditor from '../../chat/SessionNameEditor'
import type { Session } from '../../chat/core/types'
import {
  formatAbsoluteSessionTime,
  formatRelativeSessionTime,
  SESSION_ROW_CONTAIN_STYLE,
  SUMMARY_CLAMP_STYLE,
  TITLE_CLAMP_STYLE,
  type SessionRenderItem,
} from './sessionHistoryModel'

interface AISessionHistoryRowProps {
  item: SessionRenderItem
  nowTimestamp: number
  active: boolean
  editing: boolean
  renaming: boolean
  deleting: boolean
  canRename: boolean
  canDelete: boolean
  onOpenSession: (session: Session) => void
  onStartRename: (sessionId: string) => void
  onCancelRename: () => void
  onSubmitRename: (sessionId: string, nextName: string) => void
  onDeleteSession: (sessionId: string) => void
  onTogglePinSession?: (sessionId: string, pinned: boolean) => void
}

function stopActionClick(event: MouseEvent<HTMLElement>): void {
  event.preventDefault()
  event.stopPropagation()
}

function AISessionHistoryRow({
  item,
  nowTimestamp,
  active,
  editing,
  renaming,
  deleting,
  canRename,
  canDelete,
  onOpenSession,
  onStartRename,
  onCancelRename,
  onSubmitRename,
  onDeleteSession,
  onTogglePinSession,
}: AISessionHistoryRowProps) {
  const { t, locale } = useTranslation()
  const {
    session,
    sessionId,
    title,
    isPinned,
    sessionDate,
    displayMessageCount,
    summary,
    runtimeActive,
  } = item
  const relativeTime = formatRelativeSessionTime(
    locale,
    sessionDate,
    nowTimestamp,
    t('chatMini.conversationHub.time.now')
  )
  const absoluteTime = formatAbsoluteSessionTime(locale, sessionDate)
  const mutating = renaming || deleting
  const canMutate = canRename || canDelete

  return (
    <div
      className={clsx(
        'group relative w-full rounded-lg text-left transition-colors',
        active
          ? 'bg-[var(--accent-palette-surface-soft)] text-ide-text'
          : 'text-ide-muted hover:text-ide-text',
        mutating && 'opacity-75'
      )}
      style={SESSION_ROW_CONTAIN_STYLE}
    >
      {editing ? (
        <div className="px-2.5 py-1.5">
          <SessionNameEditor
            initialValue={title}
            saving={renaming}
            className="rounded-xl p-2"
            onSubmit={(nextName) => onSubmitRename(sessionId, nextName)}
            onCancel={onCancelRename}
          />
        </div>
      ) : (
        <button
          type="button"
          onClick={() => onOpenSession(session)}
          className="block w-full px-2.5 py-1.5 text-left"
          disabled={mutating}
          aria-label={t('aiSessions.openSessionAria', { name: title })}
        >
          <div className="flex items-start gap-2">
            <span
              aria-hidden="true"
              className={clsx(
                'mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full transition-colors',
                active
                  ? 'bg-[var(--accent-primary)]'
                  : ''
              )}
            />

            <div className="min-w-0 flex-1 pr-10">
              <div className="flex min-w-0 items-start justify-between gap-2">
                <div className="min-w-0 text-[12px] font-medium leading-[18px] text-ide-text" style={TITLE_CLAMP_STYLE}>
                  {isPinned ? (
                    <Pin
                      size={10}
                      aria-label={t('chat.pinnedSession')}
                      className="mr-1 inline-block shrink-0 align-[-1px] text-[var(--accent-palette-tag-fg)]"
                    />
                  ) : null}
                  {title}
                </div>
                {relativeTime ? (
                  <span className="shrink-0 text-[10px] leading-[18px] text-ide-muted" title={absoluteTime || undefined}>
                    {relativeTime}
                  </span>
                ) : null}
              </div>

              <div className="mt-0.5 flex min-w-0 items-center gap-x-1.5 text-[10px] leading-3 text-ide-muted">
                <span className="shrink-0">{displayMessageCount !== null
                  ? t('aiSessions.messageCount', { count: displayMessageCount })
                  : t('aiSessions.savedConversation')}</span>
                {sessionId ? (
                  <>
                    <span aria-hidden="true" className="">•</span>
                    <span className="truncate font-mono text-[9.5px]">{sessionId.slice(0, 8)}</span>
                  </>
                ) : null}
              </div>

              {summary ? (
                <p className="mt-0.5 text-[10.5px] leading-4 text-ide-muted" style={SUMMARY_CLAMP_STYLE}>
                  {summary}
                </p>
              ) : null}

              {(active || runtimeActive) ? (
                <div className="mt-1 flex flex-wrap items-center gap-1">
                  {active ? (
                    <span className="inline-flex items-center rounded-full px-1.5 py-0.5 text-[9px] font-semibold leading-none text-[var(--accent-palette-tag-fg)]">
                      {t('aiSessions.currentSession')}
                    </span>
                  ) : null}
                  {runtimeActive ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-status-warning/10 px-1.5 py-0.5 text-[9px] font-semibold leading-none text-status-warning">
                      <Clock3 size={9} />
                      {t('aiSessions.runtimeActive')}
                    </span>
                  ) : null}
                </div>
              ) : null}
            </div>
          </div>
        </button>
      )}

      {!editing && canMutate ? (
        <div className="pointer-events-none absolute right-2 top-1.5 flex gap-0.5 opacity-0 transition-opacity group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:opacity-100">
          {onTogglePinSession ? (
            <button
              type="button"
              onClick={(event) => {
                stopActionClick(event)
                onTogglePinSession(sessionId, !isPinned)
              }}
              disabled={mutating}
              className={clsx(
                'inline-flex h-6 w-6 items-center justify-center rounded-md transition-colors disabled:cursor-wait disabled:opacity-60',
                isPinned
                  ? 'text-[var(--accent-palette-tag-fg)] hover:bg-ide-hover'
                  : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text'
              )}
              title={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
              aria-label={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
              aria-pressed={isPinned}
            >
              {isPinned ? <PinOff size={12} /> : <Pin size={12} />}
            </button>
          ) : null}
          {canRename ? (
            <button
              type="button"
              onClick={(event) => {
                stopActionClick(event)
                onStartRename(sessionId)
              }}
              disabled={mutating}
              className="inline-flex h-6 w-6 items-center justify-center rounded-md text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-wait disabled:opacity-60"
              title={t('aiSessions.rename')}
              aria-label={t('aiSessions.renameSessionAria', { name: title })}
            >
              <Pencil size={12} />
            </button>
          ) : null}
          {canDelete ? (
            <button
              type="button"
              onClick={(event) => {
                stopActionClick(event)
                onDeleteSession(sessionId)
              }}
              disabled={mutating}
              className="inline-flex h-6 w-6 items-center justify-center rounded-md text-status-error transition-colors hover:bg-status-error/10 disabled:cursor-wait disabled:opacity-60"
              title={t('common.delete')}
              aria-label={t('aiSessions.deleteSessionAria', { name: title })}
            >
              <Trash2 size={12} />
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

export default memo(AISessionHistoryRow)
