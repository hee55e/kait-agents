import { useEffect, useState } from 'react'

import type { AiVisualIdentity } from '../../../../../api/aiCore.contract'
import {
  isCanonicalPointerUpdate,
  type BrowserControlPointerUpdate,
} from './types'

function usePrefersReducedMotion(): boolean {
  const [reducedMotion, setReducedMotion] = useState(false)

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined
    const query = window.matchMedia('(prefers-reduced-motion: reduce)')
    setReducedMotion(query.matches)
    const handleChange = () => setReducedMotion(query.matches)
    if (typeof query.addEventListener === 'function') {
      query.addEventListener('change', handleChange)
      return () => query.removeEventListener('change', handleChange)
    }
    query.addListener?.(handleChange)
    return () => query.removeListener?.(handleChange)
  }, [])

  return reducedMotion
}

function initialsFromLabel(label: string | null | undefined): string {
  const tokens = String(label || '').trim().split(/\s+/).filter(Boolean)
  if (tokens.length === 0) return 'AI'
  return tokens.slice(0, 2).map((token) => token[0]?.toUpperCase() || '').join('') || 'AI'
}

interface AgentCursorOverlayProps {
  pointer: BrowserControlPointerUpdate | null
  identity: AiVisualIdentity | null
  label?: string | null
  isActive?: boolean
}

export default function AgentCursorOverlay({
  pointer,
  identity,
  label,
  isActive = true,
}: AgentCursorOverlayProps) {
  const reducedMotion = usePrefersReducedMotion()
  if (!isActive || !isCanonicalPointerUpdate(pointer)) {
    return null
  }

  const haloColor = identity?.cursor.haloColor || '#94a3b8'
  const primary = identity?.palette.primary || '#cbd5e1'
  const accent = identity?.palette.accent || '#94a3b8'
  const contrast = identity?.palette.contrast || '#ffffff'
  const displayLabel = label || identity?.fingerprint.shortCode || 'AI'
  const shortLabel = identity?.cursor.labelMode === 'initials'
    ? initialsFromLabel(displayLabel)
    : displayLabel

  return (
    <div
      data-testid="browser-agent-cursor"
      data-coordinate-basis="canonical"
      data-reduced-motion={reducedMotion ? 'true' : 'false'}
      data-trail-style={reducedMotion ? 'none' : identity?.cursor.trailStyle || 'none'}
      data-ripple-style={reducedMotion ? 'none' : identity?.cursor.clickRippleStyle || 'ring'}
      className="pointer-events-none absolute z-20 select-none"
      style={{
        left: pointer.x,
        top: pointer.y,
        transform: 'translate(-4px, -4px)',
      }}
      aria-label={`AI cursor ${displayLabel}`}
    >
      <div
        className="pointer-events-none absolute -left-4 -top-4 h-8 w-8 rounded-full border"
        style={{
          borderColor: haloColor,
          boxShadow: reducedMotion ? `0 0 0 1px ${haloColor}` : `0 0 18px ${haloColor}`,
          opacity: 0.62,
        }}
      />
      {!reducedMotion && pointer.phase === 'click' ? (
        <div
          data-testid="browser-agent-click-ripple"
          className="pointer-events-none absolute -left-5 -top-5 h-10 w-10 rounded-full border"
          style={{
            borderColor: accent,
            boxShadow: `0 0 22px ${haloColor}`,
            opacity: 0.5,
          }}
        />
      ) : null}
      <div className="pointer-events-none relative h-7 w-6">
        <svg
          width="24"
          height="28"
          viewBox="0 0 24 28"
          fill="none"
          role="img"
          aria-hidden="true"
          className="drop-shadow-[0_2px_5px_rgba(0,0,0,0.65)]"
        >
          <path
            d="M4 2.5L20 15.4L12.9 16.2L9.1 25.5L4 2.5Z"
            fill="#0b1020"
            stroke={contrast}
            strokeWidth="2.8"
            strokeLinejoin="round"
          />
          <path
            d="M4 2.5L20 15.4L12.9 16.2L9.1 25.5L4 2.5Z"
            fill={primary}
            fillOpacity="0.86"
            stroke={haloColor}
            strokeWidth="1.1"
            strokeLinejoin="round"
          />
        </svg>
      </div>
      <div
        data-testid="browser-agent-cursor-label"
        className="pointer-events-none absolute left-5 top-5 max-w-[180px] truncate rounded-full border px-2 py-0.5 text-[10px] font-semibold"
        style={{
          borderColor: haloColor,
          backgroundColor: 'rgba(11,16,32,0.88)',
          color: contrast,
          boxShadow: `0 0 14px color-mix(in srgb, ${haloColor} 45%, transparent)`,
        }}
      >
        {shortLabel}
      </div>
    </div>
  )
}
