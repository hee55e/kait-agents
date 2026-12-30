import {
  BellDot,
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  UserRound,
  UsersRound,
} from 'lucide-react'
import { memo, useCallback, useId, useMemo, useState, type ReactNode } from 'react'

import type { TranslationKey } from '../../../locales'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import { AIIdentityAvatar } from '../../ui/AIIdentityAvatar'
import {
  COLLABORATION_RELATION_LABEL_KEYS,
  WORKER_STATUS_LABEL_KEYS,
  type SessionCollaborationEntity,
  type SessionObservationPresentation,
} from './sessionCollaborationModel'

export const COLLABORATION_PAGE_SIZE = 8

export type SessionCollaborationTranslate = (
  key: TranslationKey,
  params?: Record<string, string | number>,
) => string

export interface SessionCollaborationPanelViewProps {
  sessionId: string
  sessionName?: string | null
  entities: SessionCollaborationEntity[]
  observation: SessionObservationPresentation
  t: SessionCollaborationTranslate
  onStartObservation: () => void
  onStopObservation: () => void
  onMarkSeen: () => void
  onOpenEntity: (entity: SessionCollaborationEntity) => void
  initialExpanded?: boolean
  initialVisibleCount?: number
}

interface CollaborationDisclosureState {
  sessionId: string
  expanded: boolean
  visibleCount: number
}

function statusToneClass(status: SessionCollaborationEntity['status']): string {
  switch (status) {
    case 'running':
      return 'bg-status-warning'
    case 'terminal_unread':
    case 'blocked':
      return 'bg-ide-accent'
    case 'failed':
    case 'cancelled':
      return 'bg-status-error'
    case 'completed':
    case 'seen':
      return 'bg-status-success'
    default:
      return 'bg-ide-muted/55'
  }
}

function EntityAvatar({ entity }: { entity: SessionCollaborationEntity }) {
  const isHuman = entity.kind === 'owner_user' || entity.kind === 'external_user'
  const profileImageUrl = toRenderableProfileImageUrl(entity.profileImageUrl)
  const shapeClass = isHuman ? 'rounded-full' : 'rounded-lg'

  if (!isHuman) {
    return (
      <AIIdentityAvatar
        aiInstanceId={entity.aiInstanceId || entity.sourceId}
        profileImageUrl={profileImageUrl}
        alt={entity.name}
        decorative
        size={28}
        imageShape="rounded"
      />
    )
  }

  if (profileImageUrl) {
    return (
      <img
        src={profileImageUrl}
        alt=""
        className={`h-7 w-7 shrink-0 object-cover ${shapeClass}`}
        draggable={false}
      />
    )
  }

  return (
    <span
      className={`flex h-7 w-7 shrink-0 items-center justify-center border border-ide-border/70 bg-ide-bg text-ide-muted ${shapeClass}`}
      aria-hidden="true"
    >
      <UserRound size={13} />
    </span>
  )
}

function EntityRow({
  entity,
  relationLabel,
  statusLabel,
  openLabel,
  onOpen,
}: {
  entity: SessionCollaborationEntity
  relationLabel: string
  statusLabel: string | null
  openLabel: string
  onOpen?: () => void
}) {
  const content: ReactNode = (
    <>
      <EntityAvatar entity={entity} />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[11px] font-semibold leading-4 text-ide-text">
          {entity.name}
        </span>
        <span className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[9.5px] leading-3 text-ide-muted">
          <span className="truncate">{relationLabel}</span>
          {statusLabel ? (
            <>
              <span aria-hidden="true">·</span>
              <span className="inline-flex shrink-0 items-center gap-1">
                <span className={`h-1.5 w-1.5 rounded-full ${statusToneClass(entity.status)}`} aria-hidden="true" />
                {statusLabel}
              </span>
            </>
          ) : null}
        </span>
      </span>
      {onOpen ? <ChevronRight size={12} className="shrink-0" aria-hidden="true" /> : null}
    </>
  )

  return (
    <div role="listitem">
      {onOpen ? (
        <button
          type="button"
          onClick={onOpen}
          className="flex w-full items-center gap-2 rounded-xl px-2 py-1.5 text-left transition-colors focus:outline-none focus-visible:ring-2"
          aria-label={openLabel}
        >
          {content}
        </button>
      ) : (
        <div
          className="flex items-center gap-2 rounded-xl px-2 py-1.5"
          aria-label={openLabel}
        >
          {content}
        </div>
      )}
    </div>
  )
}

function SessionCollaborationPanelView({
  sessionId,
  sessionName = null,
  entities,
  observation,
  t,
  onStartObservation,
  onStopObservation,
  onMarkSeen,
  onOpenEntity,
  initialExpanded = false,
  initialVisibleCount = COLLABORATION_PAGE_SIZE,
}: SessionCollaborationPanelViewProps) {
  const entityListId = useId()
  const normalizedInitialVisibleCount = Math.max(
    COLLABORATION_PAGE_SIZE,
    Math.floor(initialVisibleCount),
  )
  const [disclosure, setDisclosure] = useState<CollaborationDisclosureState>(() => ({
    sessionId,
    expanded: initialExpanded,
    visibleCount: normalizedInitialVisibleCount,
  }))

  const disclosureMatchesSession = disclosure.sessionId === sessionId
  const expanded = disclosureMatchesSession && disclosure.expanded
  const visibleCount = disclosureMatchesSession
    ? disclosure.visibleCount
    : normalizedInitialVisibleCount
  const visibleEntities = useMemo(
    () => entities.slice(0, visibleCount),
    [entities, visibleCount],
  )
  const remainingEntityCount = Math.max(0, entities.length - visibleEntities.length)

  const handleToggleExpanded = useCallback(() => {
    setDisclosure((previous) => {
      const current = previous.sessionId === sessionId
        ? previous
        : {
            sessionId,
            expanded: initialExpanded,
            visibleCount: normalizedInitialVisibleCount,
          }

      if (current.expanded) {
        return {
          ...current,
          expanded: false,
          visibleCount: normalizedInitialVisibleCount,
        }
      }

      return {
        ...current,
        expanded: true,
      }
    })
  }, [initialExpanded, normalizedInitialVisibleCount, sessionId])

  const handleLoadMore = useCallback(() => {
    setDisclosure((previous) => {
      const currentVisibleCount = previous.sessionId === sessionId
        ? previous.visibleCount
        : normalizedInitialVisibleCount
      return {
        sessionId,
        expanded: true,
        visibleCount: currentVisibleCount + COLLABORATION_PAGE_SIZE,
      }
    })
  }, [normalizedInitialVisibleCount, sessionId])

  const observationLabel = t(
    observation.state === 'attention'
      ? 'aiSessions.collaboration.observation.attention'
      : observation.state === 'observing'
        ? 'aiSessions.collaboration.observation.observing'
        : 'aiSessions.collaboration.observation.notObserving',
  )

  return (
    <section
      className="rounded-2xl border border-ide-border/70 p-2"
      aria-label={t('aiSessions.collaboration.ariaLabel')}
    >
      <div className="flex items-start gap-1.5 px-1 pb-1">
        <button
          type="button"
          onClick={handleToggleExpanded}
          className="flex min-w-0 flex-1 items-start gap-1.5 rounded-xl px-1 py-1 text-left transition-colors hover:bg-ide-hover focus:outline-none focus-visible:ring-2"
          aria-expanded={expanded}
          aria-controls={expanded ? entityListId : undefined}
          aria-label={t(
            expanded
              ? 'aiSessions.collaboration.collapseAria'
              : 'aiSessions.collaboration.expandAria',
            { count: entities.length },
          )}
        >
          <UsersRound size={12} className="mt-0.5 shrink-0 text-ide-accent" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            <span className="flex min-w-0 items-center gap-1.5">
              <span className="truncate text-[10.5px] font-semibold text-ide-text">
                {t('aiSessions.collaboration.title')}
              </span>
              <span className="shrink-0 rounded-full bg-ide-hover px-1.5 py-0.5 text-[9px] font-medium leading-none text-ide-muted">
                {t('aiSessions.collaboration.participantCount', { count: entities.length })}
              </span>
            </span>
            <span className="mt-0.5 block truncate text-[9.5px] leading-3 text-ide-muted">
              {sessionName || t('aiSessions.untitled')}
            </span>
          </span>
          <ChevronDown
            size={12}
            className={`mt-0.5 shrink-0 text-ide-muted transition-transform ${expanded ? 'rotate-180' : ''}`}
            aria-hidden="true"
          />
        </button>

        {observation.canStart ? (
          <button
            type="button"
            onClick={onStartObservation}
            className="inline-flex h-7 shrink-0 items-center gap-1 rounded-full border border-ide-border/70 bg-ide-panel px-2 text-[9.5px] font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text focus:outline-none focus-visible:ring-2"
            aria-label={t('aiSessions.collaboration.observation.startAria')}
            title={t('aiSessions.collaboration.observation.start')}
          >
            <Eye size={11} aria-hidden="true" />
            {t('aiSessions.collaboration.observation.start')}
          </button>
        ) : observation.canStop ? (
          <button
            type="button"
            onClick={onStopObservation}
            className="inline-flex h-7 shrink-0 items-center gap-1 rounded-full border border-ide-border/70 bg-ide-panel px-2 text-[9.5px] font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text focus:outline-none focus-visible:ring-2"
            aria-label={t('aiSessions.collaboration.observation.stopAria')}
            title={t('aiSessions.collaboration.observation.stop')}
          >
            <EyeOff size={11} aria-hidden="true" />
            {t('aiSessions.collaboration.observation.stop')}
          </button>
        ) : observation.canMarkSeen ? (
          <button
            type="button"
            onClick={onMarkSeen}
            className="inline-flex h-7 shrink-0 items-center gap-1 rounded-full border border-ide-accent/30 bg-[var(--accent-palette-surface)] px-2 text-[9.5px] font-semibold text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--accent-palette-support-a-muted)] focus:outline-none focus-visible:ring-2"
            aria-label={t('aiSessions.collaboration.observation.markSeenAria')}
            title={t('aiSessions.collaboration.observation.markSeen')}
          >
            <BellDot size={11} aria-hidden="true" />
            {t('aiSessions.collaboration.observation.markSeen')}
          </button>
        ) : (
          <span
            className="inline-flex h-7 shrink-0 items-center gap-1 rounded-full px-2 text-[9.5px] font-medium text-ide-muted"
            aria-label={observationLabel}
          >
            <Eye size={11} aria-hidden="true" />
            {observationLabel}
          </span>
        )}
      </div>

      {expanded ? (
        <div className="mt-1 border-t border-ide-border/50 pt-1">
          <div
            id={entityListId}
            data-testid="collaboration-entity-scroll"
            className="max-h-64 space-y-0.5 overflow-y-auto overscroll-contain pr-1 scrollbar-thin"
            role="list"
          >
            {visibleEntities.map((entity) => {
              const relationLabel = t(COLLABORATION_RELATION_LABEL_KEYS[entity.relation])
              const statusLabel = entity.status ? t(WORKER_STATUS_LABEL_KEYS[entity.status]) : null
              const canOpen = entity.relation === 'called_worker' && Boolean(entity.sessionId)
              return (
                <EntityRow
                  key={entity.id}
                  entity={entity}
                  relationLabel={relationLabel}
                  statusLabel={statusLabel}
                  openLabel={canOpen
                    ? t('aiSessions.collaboration.openWorkerAria', { name: entity.name })
                    : t('aiSessions.collaboration.entityAria', {
                      name: entity.name,
                      relation: relationLabel,
                    })}
                  onOpen={canOpen ? () => onOpenEntity(entity) : undefined}
                />
              )
            })}
          </div>

          {remainingEntityCount > 0 ? (
            <button
              type="button"
              onClick={handleLoadMore}
              className="mt-1 flex h-7 w-full items-center justify-center rounded-lg text-[9.5px] font-semibold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text focus:outline-none focus-visible:ring-2"
              aria-label={t('aiSessions.collaboration.loadMoreAria', {
                count: Math.min(COLLABORATION_PAGE_SIZE, remainingEntityCount),
                remaining: remainingEntityCount,
              })}
            >
              {t('aiSessions.collaboration.loadMore', {
                count: Math.min(COLLABORATION_PAGE_SIZE, remainingEntityCount),
                remaining: remainingEntityCount,
              })}
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  )
}

export default memo(SessionCollaborationPanelView)
