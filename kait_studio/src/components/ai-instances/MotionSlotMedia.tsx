import { useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'

import type { AiMotionAvatar } from '../../api/aiMotionAvatar.contract'
import { resolveMediaUrlForRender } from '../../utils/mediaUrl'
import MotionAvatarCanvas from './MotionAvatarCanvas'
import { motionSlotFitsSurface, motionSlotMedia, resolveMotionSlot } from './motionAvatarSlots'

export type MotionSlotSurface = 'profile' | 'overlay'

export interface MotionSlotMediaProps {
  avatar: AiMotionAvatar | null | undefined
  /** Open activity key. The renderer never interprets it beyond slot lookup. */
  activity?: string | null
  surface?: MotionSlotSurface
  className?: string
  title?: string
  /** Render the atlas lane through MotionAvatarCanvas (overlay behaviour). */
  pointerPoint?: { x: number; y: number; space: 'client' | 'screen' } | null
}

/**
 * Renders whichever media lane the resolved activity slot declares.
 *
 * The atlas lane delegates to MotionAvatarCanvas, so a new activity can reuse
 * existing sprite rows with no new art. The video lane plays a clip and shows
 * its poster before playback starts: mobile Chromium does not paint the first
 * frame from `preload="metadata"` alone, so a slot without a poster is a black
 * box on a phone (measured 2026-12-11 on the kait-media VideoCard).
 *
 * When no slot answers for the activity, this renders nothing and the caller
 * keeps whatever it was already showing. It never blanks the surface.
 */
export function MotionSlotMedia({
  avatar,
  activity,
  surface = 'profile',
  className,
  title,
  pointerPoint,
}: MotionSlotMediaProps) {
  const slot = useMemo(() => resolveMotionSlot(avatar, activity), [avatar, activity])
  const lane = motionSlotMedia(slot)
  const fits = motionSlotFitsSurface(slot, surface)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const [reducedMotion, setReducedMotion] = useState(false)

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined
    const query = window.matchMedia('(prefers-reduced-motion: reduce)')
    setReducedMotion(query.matches)
    const onChange = (event: MediaQueryListEvent) => setReducedMotion(event.matches)
    query.addEventListener('change', onChange)
    return () => query.removeEventListener('change', onChange)
  }, [])

  const videoSrc = lane === 'video' && slot ? resolveMediaUrlForRender(slot.asset_url) : null
  const posterSrc = lane === 'video' && slot ? resolveMediaUrlForRender(slot.poster_url) : null

  // Autoplay is a courtesy, not the contract: a blocked play() leaves the
  // poster visible, which is still the correct still frame.
  useEffect(() => {
    const element = videoRef.current
    if (!element || !videoSrc || reducedMotion) return undefined
    const attempt = element.play()
    if (attempt && typeof attempt.catch === 'function') {
      attempt.catch(() => undefined)
    }
    return undefined
  }, [videoSrc, reducedMotion])

  if (!slot || !lane || !fits) return null

  if (lane === 'atlas') {
    return (
      <MotionAvatarCanvas
        avatar={avatar}
        state={slot.state}
        className={className}
        title={title ?? slot.label}
        pointerPoint={pointerPoint}
      />
    )
  }

  if (!videoSrc) return null

  return (
    <video
      ref={videoRef}
      src={videoSrc}
      poster={posterSrc || undefined}
      className={clsx('motion-slot-video', className)}
      aria-label={title ?? slot.label ?? 'AI motion avatar'}
      role="img"
      muted={slot.muted !== false}
      loop={slot.loop !== false}
      playsInline
      preload="metadata"
      disablePictureInPicture
      controls={false}
      data-motion-slot-activity={slot.activity}
      data-motion-slot-media="video"
    />
  )
}

export default MotionSlotMedia
