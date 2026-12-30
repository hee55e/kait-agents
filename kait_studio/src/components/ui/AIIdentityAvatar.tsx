import { memo, useEffect, useMemo, useState, type CSSProperties } from 'react'
import clsx from 'clsx'

import { resolveAiVisualIdentity } from '../../utils/aiVisualIdentity'
import { buildProfileImageDerivativeSources } from '../../utils/profileImageDerivative'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'

export type AIIdentityAvatarSize = 'xs' | 'sm' | 'md' | 'lg' | 'xl' | number
export type AIIdentityAvatarState = 'idle' | 'streaming'
export type AIIdentityAvatarImageShape = 'circle' | 'rounded' | 'square'

export interface AIIdentityAvatarSource {
  id?: unknown
  ai_instance_id?: unknown
  name?: string
  profile_image_url?: unknown
  visual_identity?: unknown
}

export interface AIIdentityAvatarProps {
  ai?: AIIdentityAvatarSource | null
  aiInstanceId?: unknown
  profileImageUrl?: unknown
  alt?: string
  decorative?: boolean
  size?: AIIdentityAvatarSize
  state?: AIIdentityAvatarState
  inactive?: boolean
  imageShape?: AIIdentityAvatarImageShape
  className?: string
  imageClassName?: string
  testId?: string
}

const SIZE_PX: Record<Exclude<AIIdentityAvatarSize, number>, number> = {
  xs: 24,
  sm: 32,
  md: 40,
  lg: 48,
  xl: 64,
}

const FALLBACK_PRIMARY = 'var(--color-purple)'
const FALLBACK_ACCENT = 'var(--color-purple-400)'
const FALLBACK_GLOW = 'var(--accent-glow)'
const FALLBACK_CONTRAST = 'var(--on-accent-fill)'

function resolveSizePx(size: AIIdentityAvatarSize): number {
  if (typeof size === 'number') return Math.max(12, Math.round(size))
  return SIZE_PX[size]
}

function AIIdentityAvatarComponent({
  ai,
  aiInstanceId,
  profileImageUrl,
  alt,
  decorative = false,
  size = 'sm',
  state = 'idle',
  inactive = false,
  imageShape = 'circle',
  className,
  imageClassName,
  testId,
}: AIIdentityAvatarProps) {
  const rawImageUrl = profileImageUrl ?? ai?.profile_image_url
  const resolvedImageUrl = toRenderableProfileImageUrl(rawImageUrl)
  const [imageFailed, setImageFailed] = useState(false)
  // A derivative is an optimization, never a dependency: if it cannot be
  // fetched (older backend, generation failure) fall back to the original
  // before giving up and showing the identity shell.
  const [derivativeFailed, setDerivativeFailed] = useState(false)
  const sizePx = resolveSizePx(size)

  useEffect(() => {
    setImageFailed(false)
    setDerivativeFailed(false)
  }, [resolvedImageUrl])

  const identity = useMemo(() => resolveAiVisualIdentity({
    id: ai?.id,
    ai_instance_id: aiInstanceId ?? ai?.ai_instance_id,
    visual_identity: ai?.visual_identity,
  }), [ai?.id, ai?.ai_instance_id, ai?.visual_identity, aiInstanceId])

  // Avatars render at 24-64px. Requesting a source near that size avoids the
  // single-pass downscale that stair-steps a full-resolution upload.
  const derivativeSources = useMemo(
    () => buildProfileImageDerivativeSources(rawImageUrl, sizePx),
    [rawImageUrl, sizePx],
  )
  const activeDerivative = derivativeFailed ? null : derivativeSources

  const style = {
    '--ai-identity-avatar-size': `${sizePx}px`,
    '--ai-identity-primary': identity?.palette.primary ?? FALLBACK_PRIMARY,
    '--ai-identity-accent': identity?.palette.accent ?? FALLBACK_ACCENT,
    '--ai-identity-glow': identity?.palette.glow ?? FALLBACK_GLOW,
    '--ai-identity-contrast': identity?.palette.contrast ?? FALLBACK_CONTRAST,
  } as CSSProperties

  const accessibleName = alt || (ai?.name ? `${ai.name} AI profile` : 'AI profile')
  const sharedProps = {
    className: clsx('ai-identity-avatar', className),
    'data-ai-identity-avatar': 'soft-shell',
    'data-avatar-state': state,
    'data-avatar-optical-size': sizePx <= 16 ? 'micro' : sizePx <= 32 ? 'small' : 'standard',

    'data-avatar-image-shape': imageShape,
    'data-avatar-inactive': inactive ? 'true' : undefined,
    'data-testid': testId,
    style,
  }

  if (resolvedImageUrl && !imageFailed) {
    return (
      <span {...sharedProps} data-avatar-source="profile-image" aria-hidden={decorative || undefined}>
        <img
          src={activeDerivative?.src ?? resolvedImageUrl}
          srcSet={activeDerivative?.srcSet}
          sizes={activeDerivative?.sizes}
          alt={decorative ? '' : accessibleName}
          className={clsx('ai-identity-avatar__image', `ai-identity-avatar__image--${imageShape}`, imageClassName)}
          decoding="async"
          onError={() => {
            if (activeDerivative) {
              setDerivativeFailed(true)
              return
            }
            setImageFailed(true)
          }}
        />
      </span>
    )
  }

  return (
    <span
      {...sharedProps}
      data-avatar-source="soft-shell"
      role={decorative ? undefined : 'img'}
      aria-hidden={decorative || undefined}
      aria-label={decorative ? undefined : accessibleName}
      aria-busy={!decorative && state === 'streaming' ? 'true' : undefined}
    >
      <span className="ai-identity-avatar__halo" aria-hidden="true" />
      <span className="ai-identity-avatar__cap" aria-hidden="true">
        <span className="ai-identity-avatar__sheen" />
      </span>
      <span className="ai-identity-avatar__face" aria-hidden="true" />
      <span className="ai-identity-avatar__eyes" aria-hidden="true">
        <span />
        <span />
      </span>
      <span className="ai-identity-avatar__mark" aria-hidden="true" />
      <span className="ai-identity-avatar__stream" aria-hidden="true">
        <span />
        <span />
        <span />
      </span>
    </span>
  )
}

export const AIIdentityAvatar = memo(AIIdentityAvatarComponent)
export default AIIdentityAvatar
