import { memo, useMemo, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import clsx from 'clsx'
import { Loader2, Sparkles, Trash2 } from 'lucide-react'

import { useTranslation } from '../../locales'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import {
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  getSessionSubscriptionTone,
  type RuntimeAIProfileSummary,
} from './utils/sessionSubscriptions'

export interface RuntimeAIProfilesRailProps {
  profiles: RuntimeAIProfileSummary[]
  currentAIId?: string | null
  switchingAIId?: string | null
  onSelectAI: (profile: RuntimeAIProfileSummary) => void
  onDismissAI?: (profile: RuntimeAIProfileSummary) => void
  className?: string
  variant?: 'rail' | 'dock'
}

function getToneClasses(tone: ReturnType<typeof getSessionSubscriptionTone>): {
  dot: string
  ring: string
} {
  switch (tone) {
    case 'info':
      return {
        dot: 'bg-sky-400',
        ring: 'ring-sky-500/25',
      }
    case 'warning':
      return {
        dot: 'bg-amber-400',
        ring: 'ring-amber-500/25',
      }
    case 'success':
      return {
        dot: 'bg-emerald-400',
        ring: 'ring-emerald-500/25',
      }
    case 'error':
      return {
        dot: 'bg-rose-500',
        ring: 'ring-rose-500/25',
      }
    default:
      return {
        dot: 'bg-ide-muted/60',
        ring: 'ring-ide-border-subtle',
      }
  }
}

function RuntimeAIProfilesRail({
  profiles,
  currentAIId = null,
  switchingAIId = null,
  onSelectAI,
  onDismissAI,
  className,
  variant = 'rail',
}: RuntimeAIProfilesRailProps) {
  const { t } = useTranslation()

  const defaultName = t('activityBar.subscriptions.defaultName')
  const removeLabel = t('activityBar.subscriptions.remove')
  const isDock = variant === 'dock'

  const normalizedProfiles = useMemo(
    () => profiles.filter((profile) => profile?.aiInstanceId),
    [profiles]
  )

  if (normalizedProfiles.length === 0) return null

  return (
    <aside
      aria-label="Active runtime AIs"
      data-runtime-ai-variant={variant}
      className={clsx(
        isDock
          ? 'flex h-10 min-w-0 items-center gap-1 bg-transparent'
          : 'flex h-full w-[82px] shrink-0 flex-col rounded-2xl border border-ide-border/80 bg-panel-bg/45 p-2 backdrop-blur-sm',
        className,
      )}
    >
      <div className={clsx(
        'flex shrink-0 items-center justify-center text-ide-accent',
        isDock
          ? 'h-8 w-6'
          : 'mb-2 h-9 w-9 self-center rounded-2xl border border-ide-border/80 bg-ide-bg',
      )}>
        <Sparkles size={isDock ? 12 : 14} aria-hidden="true" />
      </div>

      <div className={clsx(
        isDock
          ? 'flex min-w-0 flex-1 items-center gap-1 overflow-x-auto overflow-y-hidden py-0.5'
          : 'flex-1 space-y-2 overflow-y-auto pr-0.5',
      )}>
        {normalizedProfiles.map((profile) => {
          const displayName = (profile.aiName || defaultName).trim() || defaultName
          const tone = getSessionSubscriptionTone(profile.status)
          const toneClasses = getToneClasses(tone)
          const statusLabel = t(SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[profile.status])
          const isCurrent = Boolean(currentAIId && currentAIId === profile.aiInstanceId)
          const isSwitching = Boolean(switchingAIId && switchingAIId === profile.aiInstanceId)
          const titleParts = [displayName, statusLabel]
          if (profile.sessionCount > 1) {
            titleParts.push(`${profile.sessionCount} sessions`)
          }

          const handleSelect = () => {
            if (isSwitching) return
            onSelectAI(profile)
          }

          const handleSelectKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
            if (isSwitching) return
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault()
              onSelectAI(profile)
            }
          }

          return (
            <div
              key={profile.aiInstanceId}
              role="button"
              tabIndex={isSwitching ? -1 : 0}
              onClick={handleSelect}
              onKeyDown={handleSelectKeyDown}
              aria-pressed={isCurrent}
              aria-disabled={isSwitching}
              aria-label={titleParts.join(' · ')}
              title={titleParts.join(' · ')}
              className={clsx(
                'group relative transition-all duration-150 focus:outline-none focus-visible:ring-2',
                isDock
                  ? 'flex h-8 shrink-0 items-center rounded-xl border border-transparent'
                  : 'flex w-full flex-col items-center gap-1.5 rounded-2xl border px-2 py-2 text-center',
                isDock && isCurrent
                  ? 'max-w-[118px] gap-1.5 px-1.5 text-left'
                  : null,
                isDock && !isCurrent
                  ? 'w-8 justify-center hover:bg-panel-hover'
                  : null,
                !isDock && isCurrent
                  ? 'border-ide-accent/35 shadow-[var(--elevation-panel)]'
                  : null,
                !isDock && !isCurrent
                  ? 'border-transparent hover:border-ide-border hover:bg-panel-hover'
                  : null,
                isSwitching && 'cursor-wait opacity-90',
              )}
            >
              <div className="relative shrink-0">
                <AIIdentityAvatar
                  aiInstanceId={profile.aiInstanceId}
                  profileImageUrl={profile.profileImageUrl}
                  alt={displayName}
                  decorative
                  size={isDock ? 28 : 44}
                  imageShape="rounded"
                  className={clsx('ring-1 transition-all', isCurrent ? 'ring-ide-accent/35' : 'ring-[color:var(--edge-subtle)]')}
                />

                <span
                  aria-hidden="true"
                  className={clsx(
                    'absolute rounded-full ring-2 ring-[color:var(--bg-tertiary)]',
                    isDock ? '-right-0.5 -top-0.5 h-2.5 w-2.5' : '-right-0.5 -top-0.5 h-3.5 w-3.5',
                    toneClasses.dot,
                    toneClasses.ring,
                  )}
                />

                {profile.notify ? (
                  <span className={clsx(
                    'absolute -left-0.5 -top-0.5 rounded-full bg-ide-accent ring-2 ring-[color:var(--bg-tertiary)] animate-pulse',
                    isDock ? 'h-2 w-2' : 'h-2.5 w-2.5',
                  )} />
                ) : null}

                {profile.sessionCount > 1 ? (
                  <span className={clsx(
                    'absolute -bottom-1 -right-1 inline-flex items-center justify-center rounded-full bg-panel-bg font-semibold text-ide-text',
                    isDock
                      ? 'min-w-[14px] px-0.5 text-[8px] leading-[14px]'
                      : 'min-w-[18px] border border-ide-border/80 px-1 text-[10px] leading-4',
                  )}>
                    {profile.sessionCount}
                  </span>
                ) : null}

                {onDismissAI ? (
                  <button
                    type="button"
                    onClick={(event) => {
                      event.stopPropagation()
                      onDismissAI(profile)
                    }}
                    className={clsx(
                      'absolute -bottom-1 -left-1 flex items-center justify-center rounded-full bg-panel-bg/95 text-ide-muted opacity-0 transition-opacity hover:text-status-error focus:opacity-100 group-hover:opacity-100',
                      isDock ? 'h-4 w-4' : 'h-5 w-5 border border-ide-border/80',
                    )}
                    aria-label={removeLabel}
                    title={removeLabel}
                    disabled={isSwitching}
                  >
                    <Trash2 size={isDock ? 8 : 10} />
                  </button>
                ) : null}

                {isSwitching ? (
                  <span className={clsx(
                    'absolute inset-0 flex items-center justify-center bg-panel-bg/75 backdrop-blur-[2px]',
                    isDock ? 'rounded-lg' : 'rounded-2xl',
                  )}>
                    <Loader2 size={isDock ? 11 : 14} className="loading-spinner text-ide-accent" />
                  </span>
                ) : null}
              </div>

              {isDock ? (
                isCurrent ? (
                  <span className="min-w-0 flex-1 pr-1">
                    <span className="block truncate text-[10px] font-semibold leading-3.5 text-ide-text">
                      {displayName}
                    </span>
                    <span className="block truncate text-[8.5px] leading-3 text-ide-muted">
                      {statusLabel}
                    </span>
                  </span>
                ) : null
              ) : (
                <span
                  className={clsx(
                    'w-full truncate text-[10px] font-medium leading-tight transition-colors',
                    isCurrent ? 'text-ide-text' : 'text-ide-muted group-hover:text-ide-text',
                  )}
                >
                  {displayName}
                </span>
              )}
            </div>
          )
        })}
      </div>
    </aside>
  )
}

export default memo(RuntimeAIProfilesRail)
