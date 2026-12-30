/**
 * ArtifactSkeleton - Loading skeleton for artifact generation
 *
 * Blueprint-style loading animation inspired by "Architect Bot" concept
 * Optimized for React with CSS-only animations (no DOM manipulation)
 *
 * Features:
 * - Blueprint grid background
 * - Shimmer effect on skeleton bars
 * - Type-specific skeleton layouts
 * - Streaming progress indicator
 * - Cute builder bot icon
 */
import { memo, useMemo, type ElementType } from 'react'
import { Bot, Sparkles, Code2, FileCode, GitBranch, Braces, Smartphone } from 'lucide-react'

// =============================================================================
// Types
// =============================================================================

/** Artifact types */
export type ArtifactType = 'react' | 'html' | 'mermaid' | 'code' | 'svg' | 'app'

/** Skeleton bar configuration */
interface SkeletonBarConfig {
  width: string
  height: string
  delay: number
  indent?: boolean | number
}

/** Skeleton configuration for each artifact type */
interface SkeletonTypeConfig {
  icon: ElementType
  label: string
  color: ColorName
  bars: SkeletonBarConfig[]
}

/** Color palette */
interface ColorPalette {
  primary: string
  glow: string
  shimmer: string
  bg: string
  border: string
}

/** Color names */
type ColorName = 'cyan' | 'orange' | 'pink' | 'green' | 'purple'

/** ArtifactSkeleton props */
export interface ArtifactSkeletonProps {
  /** Artifact type */
  artifactType?: ArtifactType
  /** Whether content is being streamed */
  isStreaming?: boolean
  /** Progress percentage (0-100) */
  progress?: number
  /** Custom status message */
  message?: string
}

// =============================================================================
// Constants
// =============================================================================

/** Type-specific skeleton configurations */
const SKELETON_CONFIGS: Record<ArtifactType, SkeletonTypeConfig> = {
  react: {
    icon: Code2,
    label: 'React Component',
    color: 'cyan',
    bars: [
      { width: '30%', height: 'h-6', delay: 0 },      // import statements
      { width: '45%', height: 'h-4', delay: 100 },
      { width: '25%', height: 'h-4', delay: 200, indent: true },
      { width: '60%', height: 'h-4', delay: 300, indent: true },
      { width: '40%', height: 'h-4', delay: 400, indent: true },
      { width: '55%', height: 'h-4', delay: 500, indent: true },
      { width: '35%', height: 'h-4', delay: 600 },
    ],
  },
  html: {
    icon: FileCode,
    label: 'HTML Document',
    color: 'orange',
    bars: [
      { width: '20%', height: 'h-5', delay: 0 },      // <!DOCTYPE html>
      { width: '15%', height: 'h-4', delay: 100 },    // <html>
      { width: '25%', height: 'h-4', delay: 150, indent: true },  // <head>
      { width: '50%', height: 'h-4', delay: 200, indent: 2 },
      { width: '15%', height: 'h-4', delay: 250, indent: true },
      { width: '20%', height: 'h-4', delay: 300, indent: true },  // <body>
      { width: '70%', height: 'h-4', delay: 350, indent: 2 },
      { width: '45%', height: 'h-4', delay: 400, indent: 2 },
    ],
  },
  mermaid: {
    icon: GitBranch,
    label: 'Mermaid Diagram',
    color: 'pink',
    bars: [
      { width: '25%', height: 'h-5', delay: 0 },      // graph TD
      { width: '40%', height: 'h-4', delay: 150, indent: true },
      { width: '50%', height: 'h-4', delay: 300, indent: true },
      { width: '35%', height: 'h-4', delay: 450, indent: true },
      { width: '45%', height: 'h-4', delay: 600, indent: true },
    ],
  },
  code: {
    icon: Braces,
    label: 'Source Code',
    color: 'green',
    bars: [
      { width: '40%', height: 'h-4', delay: 0 },
      { width: '55%', height: 'h-4', delay: 100 },
      { width: '30%', height: 'h-4', delay: 200, indent: true },
      { width: '65%', height: 'h-4', delay: 300, indent: true },
      { width: '45%', height: 'h-4', delay: 400 },
      { width: '50%', height: 'h-4', delay: 500, indent: true },
    ],
  },
  svg: {
    icon: Sparkles,
    label: 'SVG Graphic',
    color: 'purple',
    bars: [
      { width: '35%', height: 'h-5', delay: 0 },
      { width: '60%', height: 'h-4', delay: 200, indent: true },
      { width: '50%', height: 'h-4', delay: 400, indent: true },
      { width: '40%', height: 'h-4', delay: 600, indent: true },
    ],
  },
  app: {
    icon: Smartphone,
    label: 'App Runtime',
    color: 'purple',
    bars: [
      { width: '30%', height: 'h-6', delay: 0 },
      { width: '60%', height: 'h-4', delay: 100 },
      { width: '90%', height: 'h-40', delay: 200 }, // Preview area
      { width: '40%', height: 'h-4', delay: 300 },
    ],
  },
}

/** Color palettes for each type */
const COLOR_PALETTES: Record<ColorName, ColorPalette> = {
  cyan: {
    primary: 'var(--color-cyan)',
    glow: 'oklch(from var(--color-cyan) l c h / 0.3)',
    shimmer: 'oklch(from var(--color-cyan) l c h / 0.4)',
    bg: 'oklch(from var(--color-cyan) l c h / 0.05)',
    border: 'oklch(from var(--color-cyan) l c h / 0.2)',
  },
  orange: {
    primary: 'var(--color-orange)',
    glow: 'oklch(from var(--color-orange) l c h / 0.3)',
    shimmer: 'oklch(from var(--color-orange) l c h / 0.4)',
    bg: 'oklch(from var(--color-orange) l c h / 0.05)',
    border: 'oklch(from var(--color-orange) l c h / 0.2)',
  },
  pink: {
    primary: 'var(--color-pink)',
    glow: 'oklch(from var(--color-pink) l c h / 0.3)',
    shimmer: 'oklch(from var(--color-pink) l c h / 0.4)',
    bg: 'oklch(from var(--color-pink) l c h / 0.05)',
    border: 'oklch(from var(--color-pink) l c h / 0.2)',
  },
  green: {
    primary: 'var(--color-green)',
    glow: 'oklch(from var(--color-green) l c h / 0.3)',
    shimmer: 'oklch(from var(--color-green) l c h / 0.4)',
    bg: 'oklch(from var(--color-green) l c h / 0.05)',
    border: 'oklch(from var(--color-green) l c h / 0.2)',
  },
  purple: {
    primary: 'var(--color-purple)',
    glow: 'oklch(from var(--color-purple) l c h / 0.3)',
    shimmer: 'oklch(from var(--color-purple) l c h / 0.4)',
    bg: 'oklch(from var(--color-purple) l c h / 0.05)',
    border: 'oklch(from var(--color-purple) l c h / 0.2)',
  },
}

// =============================================================================
// Sub-components
// =============================================================================

/** BuilderBot props */
interface BuilderBotProps {
  color: ColorName
  isActive: boolean
}

/** Builder Bot SVG Component */
const BuilderBot = memo(function BuilderBot({ color, isActive }: BuilderBotProps) {
  const palette = COLOR_PALETTES[color] || COLOR_PALETTES.cyan

  return (
    <div
      className={`
        relative w-12 h-12 flex items-center justify-center
        ${isActive ? 'animate-bounce' : ''}
      `}
      style={{
        filter: 'none',
      }}
    >
      {/* Bot icon */}
      <Bot
        size={32}
        style={{ color: palette.primary }}
        className="relative z-10"
      />

      {/* Glow ring */}
      <div
        className="absolute inset-0 rounded-full animate-ping opacity-30"
        style={{ backgroundColor: palette.glow }}
      />

      {/* Working sparks (CSS only) */}
      {isActive && (
        <>
          <div
            className="absolute -right-1 top-1/2 w-1 h-1 rounded-full animate-pulse"
            style={{
              backgroundColor: 'var(--color-yellow)',
              boxShadow: 'none',
            }}
          />
          <div
            className="absolute -right-2 top-1/3 w-0.5 h-0.5 rounded-full animate-pulse"
            style={{
              backgroundColor: 'var(--color-yellow)',
              animationDelay: '150ms',
            }}
          />
        </>
      )}
    </div>
  )
})

/** SkeletonBar props */
interface SkeletonBarProps {
  width: string
  height: string
  delay: number
  indent?: boolean | number
  color: ColorName
}

/** Skeleton Bar with shimmer effect */
const SkeletonBar = memo(function SkeletonBar({ width, height, delay, indent, color }: SkeletonBarProps) {
  const palette = COLOR_PALETTES[color] || COLOR_PALETTES.cyan
  const indentLevel = typeof indent === 'number' ? indent : indent ? 1 : 0

  return (
    <div
      className={`
        ${height} rounded relative overflow-hidden
        transition-all duration-300
      `}
      style={{
        width,
        marginLeft: `${indentLevel * 24}px`,
        background: `linear-gradient(90deg, ${palette.bg} 0%, var(--modal-glass-border) 50%, ${palette.bg} 100%)`,
        border: `1px dashed ${palette.border}`,
        animationDelay: `${delay}ms`,
      }}
    >
      {/* Shimmer effect */}
      <div
        className="absolute inset-0 -translate-x-full animate-shimmer"
        style={{
          background: `linear-gradient(90deg, transparent 0%, ${palette.shimmer} 50%, transparent 100%)`,
          animationDelay: `${delay}ms`,
        }}
      />
    </div>
  )
})

/** ProgressDots props */
interface ProgressDotsProps {
  color: ColorName
}

/** Progress dots animation */
const ProgressDots = memo(function ProgressDots({ color }: ProgressDotsProps) {
  const palette = COLOR_PALETTES[color] || COLOR_PALETTES.cyan

  return (
    <div className="flex gap-1.5 items-center">
      {[0, 1, 2].map((i) => (
        <div
          key={i}
          className="w-2 h-2 rounded-full animate-pulse"
          style={{
            backgroundColor: palette.primary,
            opacity: 0.6,
            animationDelay: `${i * 200}ms`,
          }}
        />
      ))}
    </div>
  )
})

// =============================================================================
// Main Component
// =============================================================================

// Random status messages for long waits
const STATUS_MESSAGES = [
  'Creating code...',
  'Assembling components...',
  'Optimizing logic...',
  'Applying styles...',
  'Finalizing...',
]

/**
 * ArtifactSkeleton Component
 */
function ArtifactSkeleton({
  artifactType = 'react',
  isStreaming = false,
  progress = 0,
  message = '',
}: ArtifactSkeletonProps) {
  const config = SKELETON_CONFIGS[artifactType] || SKELETON_CONFIGS.react
  const palette = COLOR_PALETTES[config.color] || COLOR_PALETTES.cyan
  const TypeIcon = config.icon

  const displayMessage = message || STATUS_MESSAGES[Math.floor(progress / 20) % STATUS_MESSAGES.length]

  return (
    <div
      className="w-full h-full flex flex-col items-center justify-center p-6 relative overflow-hidden"
      style={{
        backgroundColor: 'var(--color-base)',
        // Blueprint grid pattern
        backgroundImage: `
          linear-gradient(${palette.border} 1px, transparent 1px),
          linear-gradient(90deg, ${palette.border} 1px, transparent 1px)
        `,
        backgroundSize: '20px 20px',
      }}
    >
      {/* Builder Bot */}
      <BuilderBot color={config.color} isActive={isStreaming} />

      {/* Type indicator */}
      <div
        className="flex items-center gap-2 mt-4 mb-6 px-3 py-1.5 rounded-full"
        style={{
          backgroundColor: palette.bg,
          border: `1px solid ${palette.border}`,
        }}
      >
        <TypeIcon size={14} style={{ color: palette.primary }} />
        <span className="text-xs font-medium" style={{ color: palette.primary }}>
          {config.label}
        </span>
      </div>

      {/* Skeleton content area */}
      <div
        className="w-full max-w-md p-4 rounded-lg space-y-3"
        style={{
          backgroundColor: 'rgba(15, 23, 42, 0.8)',
          border: `1px dashed ${palette.border}`,
        }}
      >
        {config.bars.map((bar, i) => (
          <SkeletonBar
            key={i}
            width={bar.width}
            height={bar.height}
            delay={bar.delay}
            indent={bar.indent}
            color={config.color}
          />
        ))}
      </div>

      {/* Status message */}
      <div className="mt-6 flex items-center gap-3">
        <ProgressDots color={config.color} />
        <span
          className="text-sm font-medium"
          style={{ color: palette.primary }}
        >
          {displayMessage}
        </span>
      </div>

      {/* Progress bar (if progress > 0) */}
      {progress > 0 && (
        <div
          className="w-48 h-1 mt-4 rounded-full overflow-hidden"
          style={{ backgroundColor: palette.bg }}
        >
          <div
            className="h-full rounded-full transition-all duration-300"
            style={{
              width: `${Math.min(progress, 100)}%`,
              backgroundColor: palette.primary,
              boxShadow: 'none',
            }}
          />
        </div>
      )}
    </div>
  )
}

export default memo(ArtifactSkeleton)
