import clsx from 'clsx'
import { Pencil, Pin, PinOff, Trash2 } from 'lucide-react'
import {
  memo,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from 'react'

import { useTranslation } from '../../../locales'
import type { AIInstance } from '../../../api/aiCore.contract'
import type { Session } from '../core/types'
import SessionNameEditor from '../SessionNameEditor'
import {
  SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS,
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  type SessionSubscriptionSummary,
} from '../utils/sessionSubscriptions'

const TITLE_CLAMP_STYLE: CSSProperties = {
  display: '-webkit-box',
  WebkitLineClamp: 2,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
}

const PREVIEW_CLAMP_STYLE: CSSProperties = {
  display: '-webkit-box',
  WebkitLineClamp: 1,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function formatCategoryLabel(category: unknown): string | null {
  const normalized = normalizeText(category)
  if (!normalized) return null

  const leaf = normalized.split('.').pop() || normalized
  return leaf.replace(/[-_]+/g, ' ')
}

function shouldShowRuntimeStatus(status?: SessionSubscriptionSummary['status'] | null): boolean {
  return (
    status === 'streaming' ||
    status === 'pending' ||
    status === 'hitl' ||
    status === 'completed' ||
    status === 'error'
  )
}

function getStatusBadgeClasses(status?: SessionSubscriptionSummary['status'] | null): string {
  switch (status) {
    case 'streaming':
      return 'chat-mini-session-status-pill chat-mini-session-status-pill--streaming'
    case 'pending':
    case 'hitl':
      return 'chat-mini-session-status-pill chat-mini-session-status-pill--pending'
    case 'completed':
      return 'chat-mini-session-status-pill chat-mini-session-status-pill--completed bg-[var(--accent-palette-support-a-muted)] text-[var(--accent-palette-tag-fg)]'
    case 'error':
      return 'chat-mini-session-status-pill chat-mini-session-status-pill--error'
    default:
      return 'chat-mini-session-status-pill chat-mini-session-status-pill--idle'
  }
}

function getSourceBadgeClasses(sourceKind?: SessionSubscriptionSummary['sourceKind'] | null): string {
  switch (sourceKind) {
    case 'trigger':
      return 'chat-mini-session-source-pill chat-mini-session-source-pill--trigger'
    case 'delegation':
      return 'chat-mini-session-source-pill chat-mini-session-source-pill--delegation'
    default:
      return 'chat-mini-session-source-pill chat-mini-session-source-pill--idle'
  }
}

function getLeadingIndicatorState(subscription: SessionSubscriptionSummary | null): {
  dot: string
  ring: string
  pulse: boolean
} | null {
  if (subscription?.status === 'streaming') {
    return { dot: 'bg-[var(--chat-mini-live-accent)]', ring: 'ring-[var(--chat-mini-live-ring)]', pulse: true }
  }
  if (subscription?.status === 'pending' || subscription?.status === 'hitl') {
    return { dot: 'bg-status-warning', ring: 'ring-status-warning/20', pulse: true }
  }
  if (subscription?.status === 'error') {
    return { dot: 'bg-status-error', ring: 'ring-status-error/20', pulse: false }
  }
  if (subscription?.status === 'completed') {
    return { dot: 'bg-[var(--accent-palette-tag-fg)]', ring: 'ring-[var(--accent-palette-support-a-muted)]', pulse: false }
  }
  return null
}

export interface ChatMiniConversationRowProps {
  session: Session
  ai: AIInstance | null
  isCurrent: boolean
  isRuntimeActive: boolean
  relativeTimeLabel: string | null
  absoluteTimeLabel: string | null
  preview: string | null
  messageCountLabel: string | null
  subscription: SessionSubscriptionSummary | null
  editing: boolean
  renaming: boolean
  onSelect: (session: Session) => void
  onStartRename: (session: Session) => void
  onDelete: (sessionId: string) => void | Promise<void>
  onSubmitRename: (sessionId: string, name: string) => void | Promise<void>
  onCancelRename: () => void
  onTogglePin?: (sessionId: string, pinned: boolean) => void | Promise<unknown>
}

function ChatMiniConversationRow({
  session,
  ai,
  isCurrent,
  isRuntimeActive,
  relativeTimeLabel,
  absoluteTimeLabel,
  preview,
  messageCountLabel,
  subscription,
  editing,
  renaming,
  onSelect,
  onStartRename,
  onDelete,
  onSubmitRename,
  onCancelRename,
  onTogglePin,
}: ChatMiniConversationRowProps) {
  const { t } = useTranslation()
  const sessionTitle = normalizeText(session.name) || t('chatMini.conversationHub.row.untitled')
  const isPinned = Boolean(session.is_pinned)
  const aiCategoryLabel = formatCategoryLabel(ai?.category) || t('chatMini.profileSheet.categoryFallback')

  const runtimeStatusLabel = subscription && shouldShowRuntimeStatus(subscription.status)
    ? t(SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[subscription.status])
    : null
  const runtimeSourceKey =
    subscription?.sourceKind === 'trigger' || subscription?.sourceKind === 'delegation'
      ? SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[subscription.sourceKind]
      : null
  const runtimeSourceLabel = runtimeSourceKey ? t(runtimeSourceKey) : null
  const showLiveLight = Boolean(
    subscription && (
      subscription.notify ||
      subscription.status === 'streaming' ||
      subscription.status === 'pending' ||
      subscription.status === 'hitl'
    )
  )
  const leadingIndicator = getLeadingIndicatorState(subscription)
  const runtimeOnly = Boolean((session as { __runtimeOnly?: unknown }).__runtimeOnly)
  const runtimeStatusClass = subscription?.status ? `chat-mini-session-row--${subscription.status}` : null

  const handleSelect = () => {
    if (editing) return
    onSelect(session)
  }

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (editing) return
    if (event.key !== 'Enter' && event.key !== ' ') return
    event.preventDefault()
    onSelect(session)
  }

  const stopSurfaceClick = (event: ReactMouseEvent<HTMLElement>) => {
    event.stopPropagation()
  }

  return (
    <div
      className={clsx(
        'chat-mini-session-row group relative overflow-hidden rounded-[22px] transition-[background-color,color,transform,box-shadow] shadow-none',
        runtimeStatusClass,
        editing
          ? 'chat-mini-session-row--editing'
          : isCurrent
            ? 'chat-mini-session-row--current'
            : isRuntimeActive
              ? 'chat-mini-session-row--runtime'
              : 'chat-mini-session-row--idle'
      )}
      role={editing ? undefined : 'button'}
      tabIndex={editing ? -1 : 0}
      aria-current={isCurrent ? 'true' : undefined}
      data-runtime-active={isRuntimeActive ? 'true' : undefined}
      onClick={handleSelect}
      onKeyDown={handleKeyDown}
    >
      <div className="flex items-start gap-2.5 px-3 py-3.5">
        <div className="mt-1 flex h-2.5 w-2.5 shrink-0 items-center justify-center" aria-hidden="true">
          {leadingIndicator ? (
            <span
              className={clsx('relative flex h-2.5 w-2.5')}
              data-testid={`chat-mini-session-indicator-${session.session_id}`}
            >
              {leadingIndicator.pulse ? (
                <span className={clsx('absolute inset-0 rounded-full opacity-35 animate-ping', leadingIndicator.dot)} />
              ) : null}
              <span className={clsx('relative h-2.5 w-2.5 rounded-full ring-4', leadingIndicator.dot, leadingIndicator.ring)} />
            </span>
          ) : null}
        </div>

        <div className="min-w-0 flex-1">
          {editing ? (
            <div onClick={stopSurfaceClick} onMouseDown={stopSurfaceClick}>
              <SessionNameEditor
                initialValue={sessionTitle}
                saving={renaming}
                onSubmit={(nextName) => {
                  void onSubmitRename(session.session_id, nextName)
                }}
                onCancel={onCancelRename}
                className="border-none bg-transparent p-0 shadow-none"
              />
            </div>
          ) : (
            <>
              <div className="flex items-start justify-between gap-3">
                <p
                  className={clsx(
                    'min-w-0 flex-1 text-[13px] leading-5 text-ide-text',
                    isCurrent ? 'font-semibold' : 'font-medium'
                  )}
                  style={TITLE_CLAMP_STYLE}
                >
                  {isPinned ? (
                    <span
                      className="mr-1 inline-flex align-[-1px] text-[var(--accent-palette-tag-fg)]"
                      data-testid={`chat-mini-session-pinned-${session.session_id}`}
                      aria-label={t('chat.pinnedSession')}
                      title={t('chat.pinnedSession')}
                    >
                      <Pin size={11} aria-hidden="true" />
                    </span>
                  ) : null}
                  {sessionTitle}
                </p>

                {relativeTimeLabel ? (
                  <span
                    className="shrink-0 text-[11px] leading-4 text-ide-muted"
                    title={absoluteTimeLabel || undefined}
                  >
                    {relativeTimeLabel}
                  </span>
                ) : null}
              </div>

              <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-[10px] leading-4 text-ide-muted">
                <span className="truncate">{aiCategoryLabel}</span>
                {messageCountLabel ? (
                  <>
                    <span aria-hidden="true">•</span>
                    <span className="truncate">{messageCountLabel}</span>
                  </>
                ) : null}
              </div>

              {preview ? (
                <p className="mt-1.5 text-[11px] leading-5 text-ide-muted" style={PREVIEW_CLAMP_STYLE}>
                  {preview}
                </p>
              ) : null}

              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                {isCurrent ? (
                  <span className="chat-mini-session-current-pill inline-flex items-center rounded-full border px-2 py-1 text-[10px] font-semibold leading-none">
                    {t('chatMini.conversationHub.row.current')}
                  </span>
                ) : null}

                {runtimeSourceLabel ? (
                  <span
                    className={clsx(
                      'inline-flex items-center gap-1.5 rounded-full border px-2 py-1 text-[10px] font-medium leading-none',
                      getSourceBadgeClasses(subscription?.sourceKind)
                    )}
                  >
                    {showLiveLight ? (
                      <span className="relative flex h-2 w-2">
                        <span className="absolute inset-0 rounded-full bg-current opacity-35 animate-ping" />
                        <span className="relative rounded-full bg-current h-2 w-2" />
                      </span>
                    ) : null}
                    {runtimeSourceLabel}
                  </span>
                ) : null}

                {runtimeStatusLabel ? (
                  <span
                    className={clsx(
                      'chat-mini-ai-tag inline-flex items-center rounded-full border px-2 py-1 text-[10px] font-semibold leading-none',
                      getStatusBadgeClasses(subscription?.status)
                    )}
                    data-testid={`chat-mini-session-status-${session.session_id}`}
                  >
                    {runtimeStatusLabel}
                  </span>
                ) : null}
              </div>
            </>
          )}
        </div>

        {!editing && !runtimeOnly ? (
          <div className="flex shrink-0 items-start gap-1">
            {onTogglePin ? (
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation()
                  void onTogglePin(session.session_id, !isPinned)
                }}
                className={clsx(
                  'chat-mini-ai-inline-action inline-flex h-7 w-7 items-center justify-center rounded-full transition-colors',
                  isPinned
                    ? 'text-[var(--accent-palette-tag-fg)]'
                    : 'chat-mini-ai-inline-action--neutral text-ide-muted hover:text-ide-accent'
                )}
                aria-label={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
                aria-pressed={isPinned}
                title={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
              >
                {isPinned ? <PinOff size={12} /> : <Pin size={12} />}
              </button>
            ) : null}
            <button
              type="button"
              onClick={(event) => {
                event.stopPropagation()
                onStartRename(session)
              }}
              className="chat-mini-ai-inline-action chat-mini-ai-inline-action--neutral inline-flex h-7 w-7 items-center justify-center rounded-full text-ide-muted transition-colors hover:text-ide-accent"
              aria-label={t('common.edit')}
              title={t('common.edit')}
            >
              <Pencil size={12} />
            </button>
            <button
              type="button"
              onClick={(event) => {
                event.stopPropagation()
                void onDelete(session.session_id)
              }}
              className="chat-mini-ai-inline-action chat-mini-ai-inline-action--neutral btn-icon-danger inline-flex h-7 w-7 items-center justify-center rounded-full text-ide-muted transition-colors hover:text-status-error"
              aria-label={t('common.delete')}
              title={t('common.delete')}
            >
              <Trash2 size={12} />
            </button>
          </div>
        ) : null}
      </div>
    </div>
  )
}

export default memo(ChatMiniConversationRow)
