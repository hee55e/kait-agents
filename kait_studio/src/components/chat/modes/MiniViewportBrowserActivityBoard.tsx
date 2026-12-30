import { useMemo } from 'react'

import { useTranslation } from '../../../locales'
import MiniViewportLiveBrowser from './MiniViewportLiveBrowser'

/**
 * Activity view: every browser the owner has open, side by side, live.
 *
 * The single live browser answers "what is happening in *this* viewport". This answers the
 * question that actually comes up when several accounts or sites are driven at once: "what
 * is happening *anywhere* right now". Aside v2 sells that as its headline feature, and the
 * reason it works there is not the capture pipeline — this codebase already had one — but
 * that every running browser is enumerated into one surface instead of one at a time.
 *
 * Each tile is the same `MiniViewportLiveBrowser` the single view uses, so a tap on any tile
 * lands in that tile's own browser. Nothing here captures, relays, or authorizes anything
 * itself; it only decides which viewports to show and how to lay them out.
 */

/** One browser the board can watch. */
export interface BrowserActivityTarget {
  /** Studio viewport instance id (stable across reconnects). */
  instanceId: string
  /** Visible Chromium viewport id the desktop renderer registered. */
  viewportId: string
  /** Backend viewport session whose stream carries this viewport's frames. */
  sessionId: string | null
  title: string
  /** Authority the desktop registered this browser under; the controller key is built from it. */
  ownerProfileId: string | null
  boundAiId: string | null
}

interface BrowserActivityInstanceLike {
  id: string
  type: string
  title?: string
  state?: Record<string, unknown> | null
  sessionId?: string | null
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

/**
 * Pick the browser viewports worth showing.
 *
 * Only `type === 'browser'` instances can produce frames: the live frame event is published
 * by the Chromium renderer, and every other viewport type has no such producer. A browser
 * instance without a resolvable viewport id is dropped rather than shown as an empty tile,
 * because an empty tile reads as "this browser died" when it only means "this tab never
 * opened one".
 */
export function collectBrowserActivityTargets(
  instances: readonly BrowserActivityInstanceLike[] | null | undefined,
): BrowserActivityTarget[] {
  if (!Array.isArray(instances)) return []
  const targets: BrowserActivityTarget[] = []
  const seen = new Set<string>()
  for (const instance of instances) {
    if (!instance || typeof instance !== 'object') continue
    if (normalizeText(instance.type) !== 'browser') continue
    const state = instance.state && typeof instance.state === 'object' ? instance.state : null
    const viewportId = normalizeText(state?.viewport_id) || normalizeText(instance.id)
    if (!viewportId) continue
    if (seen.has(viewportId)) continue
    seen.add(viewportId)
    const sessionId = normalizeText(instance.sessionId) || null
    targets.push({
      instanceId: normalizeText(instance.id) || viewportId,
      viewportId,
      sessionId,
      title: normalizeText(instance.title) || viewportId,
      ownerProfileId: normalizeText(state?.owner_profile_id) || null,
      boundAiId: normalizeText(state?.bound_ai_id) || null,
    })
  }
  return targets
}

function BrowserActivityBoard({
  instances,
  onOwnerDone,
}: {
  instances: readonly BrowserActivityInstanceLike[] | null | undefined
  onOwnerDone?: () => void
}) {
  const { t } = useTranslation()
  const targets = useMemo(() => collectBrowserActivityTargets(instances), [instances])

  if (targets.length === 0) {
    return (
      <div
        data-testid="browser-activity-board-empty"
        className="flex h-full w-full items-center justify-center px-6 text-center text-[12px] leading-5 text-white/55"
      >
        {t('chatMini.viewport.activityEmpty')}
      </div>
    )
  }

  // Two columns while the tiles are still readable, more only when the surface is wide.
  // A tile narrower than this cannot show a page anyone can act on, so the board scrolls
  // instead of shrinking past the point of use.
  return (
    <div
      data-testid="browser-activity-board"
      className="flex h-full w-full min-h-0 flex-col overflow-hidden rounded-[14px] bg-black/50"
    >
      <div className="flex shrink-0 items-center justify-between gap-2 px-2.5 py-1.5">
        <div className="min-w-0 truncate text-[11px] font-medium text-white/75">
          {t('chatMini.viewport.activityTitle')}
        </div>
        <div className="shrink-0 rounded-full bg-white/12 px-2 py-0.5 text-[10px] font-medium text-white/70">
          {t('chatMini.viewport.activityCount', { count: targets.length })}
        </div>
      </div>

      <div
        className="grid min-h-0 flex-1 gap-1.5 overflow-y-auto p-1.5"
        style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))' }}
      >
        {targets.map((target) => (
          <div
            key={target.instanceId}
            data-testid={`browser-activity-tile-${target.viewportId}`}
            className="flex min-h-[180px] min-w-0 flex-col overflow-hidden rounded-[12px] border border-white/10 bg-black/40"
          >
            <div className="flex shrink-0 items-center gap-1.5 border-b border-white/10 px-2 py-1">
              <span className="min-w-0 flex-1 truncate text-[10px] font-medium text-white/70" title={target.title}>
                {target.title}
              </span>
            </div>
            <div className="min-h-0 flex-1">
              <MiniViewportLiveBrowser
                viewportId={target.viewportId}
                sessionId={target.sessionId}
                ownerProfileId={target.ownerProfileId}
                boundAiId={target.boundAiId}
                onOwnerDone={onOwnerDone}
              />
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

export default BrowserActivityBoard
