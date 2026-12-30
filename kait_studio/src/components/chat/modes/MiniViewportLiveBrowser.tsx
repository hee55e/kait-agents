import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'

import apiClient from '../../../api/client'
import { useTranslation } from '../../../locales'
import { createViewportSessionAuthoritySnapshot } from '../../viewport/viewportSessionAuthority'

/**
 * The owner's own browser screen, watched and operated from a phone.
 *
 * This exists because a phone cannot host the desktop webview: the browser lives in the
 * Electron renderer, and the phone is a separate window. So the phone shows the frames the
 * desktop already produces and sends back the taps the owner makes on them.
 *
 * It is deliberately not built on the mini-viewport projection layer. That layer is a
 * summary of viewport state for a small card — it caps inline images far below a live frame
 * and strips screenshot keys from mirrored browser state. A live screen is a different thing
 * with a different lifetime, so it gets its own state.
 *
 * Nothing here decides whether a page is a human gate. The owner looks at the screen and acts
 * on it; this component only carries pixels one way and taps the other.
 */

const LIVE_FRAME_TYPE = 'browser_live_frame'

export interface MiniViewportLiveFrame {
  image: string
  width: number
  height: number
  url?: string
  title?: string
  seq?: number
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

/**
 * Read a live frame out of a viewport stream event.
 *
 * A frame without a usable size is dropped rather than guessed at: the owner's tap is
 * converted into frame pixels, so a wrong size would aim somewhere they did not touch.
 */
export function parseLiveFrameEvent(stateValue: unknown): MiniViewportLiveFrame | null {
  const state = asRecord(stateValue)
  if (!state || state.type !== LIVE_FRAME_TYPE) return null
  const frame = asRecord(state.frame)
  if (!frame) return null
  const image = typeof frame.image === 'string' ? frame.image.trim() : ''
  const width = Number(frame.width)
  const height = Number(frame.height)
  if (!image) return null
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return null
  return {
    image,
    width,
    height,
    url: typeof frame.url === 'string' ? frame.url : undefined,
    title: typeof frame.title === 'string' ? frame.title : undefined,
    seq: typeof frame.seq === 'number' ? frame.seq : undefined,
  }
}

type LivePhase = 'connecting' | 'waiting' | 'live' | 'error'

function MiniViewportLiveBrowser({
  viewportId,
  sessionId,
  ownerProfileId,
  boundAiId,
  onOwnerDone,
}: {
  viewportId: string
  sessionId: string | null
  ownerProfileId?: string | null
  boundAiId?: string | null
  onOwnerDone?: () => void
}) {
  const { t } = useTranslation()
  // The desktop registered this browser under the authority it derived (an AI id for an
  // AI-bound viewport, the signed-in user otherwise). Backend controller lookup is keyed by
  // {viewport_id, user_id, owner_profile_id}, so a watcher that omits the owner resolves to
  // the user and misses every AI-bound browser. Carry the same scope the desktop used.
  const scope = useMemo(
    () => createViewportSessionAuthoritySnapshot(ownerProfileId, boundAiId),
    [boundAiId, ownerProfileId],
  )
  const [frame, setFrame] = useState<MiniViewportLiveFrame | null>(null)
  const [phase, setPhase] = useState<LivePhase>('connecting')
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const stageRef = useRef<HTMLDivElement | null>(null)
  const [stage, setStage] = useState({ width: 0, height: 0 })

  // The frame is drawn at the largest size that fits, so the image box is exactly the
  // picture. That makes a touch position map to a frame pixel with one division.
  useEffect(() => {
    const element = stageRef.current
    if (!element) return
    const measure = () => {
      const bounds = element.getBoundingClientRect()
      setStage((prev) => (
        prev.width === Math.round(bounds.width) && prev.height === Math.round(bounds.height)
          ? prev
          : { width: Math.round(bounds.width), height: Math.round(bounds.height) }
      ))
    }
    measure()
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure)
      return () => window.removeEventListener('resize', measure)
    }
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  // Ask the desktop to start sharing before waiting for frames, and stop when this view
  // goes away. Capturing a viewport is expensive, so it must not outlive the watcher.
  useEffect(() => {
    let cancelled = false
    void apiClient.setChromiumBrowserLiveView(viewportId, true, scope).then((result) => {
      if (cancelled) return
      if (result?.success === false) {
        setPhase('error')
        setNotice(result.error || null)
      }
    }).catch((error: unknown) => {
      if (cancelled) return
      setPhase('error')
      setNotice((error as Error)?.message || null)
    })
    return () => {
      cancelled = true
      void apiClient.setChromiumBrowserLiveView(viewportId, false, scope).catch(() => {
        // Stopping is best-effort; the desktop also stops when its socket closes.
      })
    }
  }, [scope, viewportId])

  useEffect(() => {
    if (!sessionId) {
      setPhase('error')
      return
    }
    const abortController = new AbortController()
    let cancelled = false
    void apiClient.subscribeViewportStream(
      sessionId,
      (sseEvent) => {
        if (cancelled || sseEvent.event !== 'viewport_state_update') return
        const eventData = asRecord(sseEvent.data)
        const nextFrame = parseLiveFrameEvent(eventData?.state)
        if (!nextFrame) return
        setFrame(nextFrame)
        setPhase('live')
      },
      abortController.signal,
      scope.ownerProfileId,
      scope.boundAiId,
    ).catch((error: unknown) => {
      if (cancelled || (error as Error)?.name === 'AbortError') return
      setPhase('error')
      setNotice((error as Error)?.message || null)
    })
    return () => {
      cancelled = true
      abortController.abort()
    }
  }, [scope, sessionId])

  const display = useMemo(() => {
    if (!frame || !stage.width || !stage.height) return null
    const scale = Math.min(stage.width / frame.width, stage.height / frame.height)
    if (!Number.isFinite(scale) || scale <= 0) return null
    return {
      width: Math.max(1, Math.round(frame.width * scale)),
      height: Math.max(1, Math.round(frame.height * scale)),
    }
  }, [frame, stage.height, stage.width])

  const handleTap = useCallback(async (event: ReactPointerEvent<HTMLImageElement>) => {
    if (!frame || busy) return
    const bounds = event.currentTarget.getBoundingClientRect()
    if (!bounds.width || !bounds.height) return
    // The image box is the picture, so this is the frame pixel the owner actually touched.
    const x = ((event.clientX - bounds.left) / bounds.width) * frame.width
    const y = ((event.clientY - bounds.top) / bounds.height) * frame.height
    setBusy(true)
    setNotice(null)
    try {
      const result = await apiClient.clickChromiumBrowser(viewportId, x, y, scope)
      if (result?.success === false) setNotice(result.error || null)
    } catch (error: unknown) {
      setNotice((error as Error)?.message || null)
    } finally {
      setBusy(false)
    }
  }, [busy, frame, scope, viewportId])

  const submitText = useCallback(async () => {
    const text = draft
    if (!text.trim()) return
    setBusy(true)
    setNotice(null)
    try {
      const result = await apiClient.typeChromiumBrowser(viewportId, text, scope)
      if (result?.success === false) {
        setNotice(result.error || null)
      } else {
        setDraft('')
      }
    } catch (error: unknown) {
      setNotice((error as Error)?.message || null)
    } finally {
      setBusy(false)
    }
  }, [draft, scope, viewportId])

  const statusText = phase === 'live'
    ? (frame?.title || frame?.url || t('chatMini.viewport.liveTitle'))
    : phase === 'error'
      ? t('chatMini.viewport.liveUnavailable')
      : phase === 'waiting'
        ? t('chatMini.viewport.liveWaiting')
        : t('chatMini.viewport.liveConnecting')

  return (
    <div
      data-testid="mini-viewport-live-browser"
      className="flex h-full w-full flex-col overflow-hidden rounded-[14px] bg-black/60"
    >
      <div className="flex shrink-0 items-center justify-between gap-2 px-2.5 py-1.5">
        <div className="min-w-0 truncate text-[11px] text-white/70">{statusText}</div>
        {phase === 'live' ? (
          <div className="shrink-0 rounded-full bg-emerald-400/20 px-2 py-0.5 text-[10px] font-medium text-emerald-200">
            {t('chatMini.viewport.liveBadge')}
          </div>
        ) : null}
      </div>

      <div ref={stageRef} className="relative flex min-h-0 flex-1 items-center justify-center">
        {display && frame ? (
          <img
            src={frame.image}
            width={display.width}
            height={display.height}
            alt={frame.title || t('chatMini.viewport.liveTitle')}
            onPointerDown={handleTap}
            draggable={false}
            className="select-none touch-none"
            style={{ cursor: busy ? 'progress' : 'crosshair' }}
          />
        ) : (
          <div className="px-4 text-center text-[11px] leading-5 text-white/55">
            {statusText}
          </div>
        )}
      </div>

      {notice ? (
        <div className="shrink-0 px-2.5 pb-1 text-[10px] leading-4 text-amber-200/80">{notice}</div>
      ) : null}

      <div className="flex shrink-0 items-center gap-1.5 border-t border-white/10 px-2 py-1.5">
        <input
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void submitText()
          }}
          placeholder={t('chatMini.viewport.liveTypePlaceholder')}
          className="min-w-0 flex-1 rounded-lg bg-white/10 px-2 py-1.5 text-[12px] text-white placeholder:text-white/40 focus:outline-none focus:ring-1 focus:ring-white/30"
        />
        <button
          type="button"
          onClick={() => void submitText()}
          disabled={busy || !draft.trim()}
          className="shrink-0 rounded-lg bg-white/15 px-2.5 py-1.5 text-[11px] font-medium text-white disabled:opacity-40"
        >
          {t('chatMini.viewport.liveSend')}
        </button>
        {onOwnerDone ? (
          <button
            type="button"
            onClick={onOwnerDone}
            className="shrink-0 rounded-lg bg-emerald-400/25 px-2.5 py-1.5 text-[11px] font-semibold text-emerald-100"
          >
            {t('chatMini.viewport.liveDone')}
          </button>
        ) : null}
      </div>
    </div>
  )
}

export default MiniViewportLiveBrowser
