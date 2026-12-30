import clsx from 'clsx'
import type { CSSProperties } from 'react'

const THEMED_TOOL_ICON_PATTERN = /^\/tool-icons\/.+\.svg(?:\?.*)?$/i
const AGENT_ICON_COLOR_MAP: Record<string, string> = {
  '/tool-icons/agent/delegate_task.svg': '#14B8A6',
  '/tool-icons/agent/fetch_delegation_result.svg': '#6366F1',
  '/tool-icons/agent/scan_intelligence_network.svg': '#0EA5E9',
  '/tool-icons/agent/gemini_browser_agent.svg': '#8B5CF6',
}
const CATEGORY_COLOR_MAP: Array<[RegExp, string]> = [
  [/^\/tool-icons\/ai_builder\//i, '#C084FC'],
  [/^\/tool-icons\/filesystem\//i, '#38BDF8'],
  [/^\/tool-icons\/system\//i, '#22C55E'],
  [/^\/tool-icons\/utility\//i, '#94A3B8'],
  [/^\/tool-icons\/toolsmith\//i, '#A78BFA'],
  [/^\/tool-icons\/corpus\//i, '#F59E0B'],
  [/^\/tool-icons\/search\//i, '#06B6D4'],
  [/^\/tool-icons\/communication\//i, '#22D3EE'],
  [/^\/tool-icons\/ffmpeg\//i, '#FB7185'],
  [/^\/tool-icons\/media\//i, '#F97316'],
  [/^\/tool-icons\/planning\//i, '#34D399'],
  [/^\/tool-icons\/rag\//i, '#F59E0B'],
  [/^\/tool-icons\/self_graph\//i, '#60A5FA'],
  [/^\/tool-icons\/self_trigger\//i, '#A3E635'],
  [/^\/tool-icons\/code_execution\//i, '#2DD4BF'],
  [/^\/tool-icons\/core\//i, '#818CF8'],
  [/^\/tool-icons\/profile\//i, '#34D399'],
  [/^\/tool-icons\/external_agent\//i, '#F43F5E'],
  [/^\/tool-icons\/meta\//i, '#64748B'],
  [/^\/tool-icons\/viewport\//i, '#06B6D4'],
  [/^\/tool-icons\/memory\//i, '#C084FC'],
  [/^\/tool-icons\/agent\//i, '#8B5CF6'],
]
const ICON_COLOR_MAP: Record<string, string> = {
  ...AGENT_ICON_COLOR_MAP,
  '/tool-icons/search/tavily.svg': '#14B8A6',
  '/tool-icons/search/serper.svg': '#60A5FA',
  '/tool-icons/search/serpapi.svg': '#F97316',
  '/tool-icons/search/firecrawl.svg': '#EF4444',
  '/tool-icons/search/jina.svg': '#10B981',
}
const EXTERNAL_TOOL_ICON_PREFIX = '/tool-icons/external/'

export function isThemedToolIconUrl(iconUrl?: string | null): boolean {
  if (!iconUrl) return false
  const normalized = iconUrl.trim()
  if (normalized.startsWith(EXTERNAL_TOOL_ICON_PREFIX)) return false
  return THEMED_TOOL_ICON_PATTERN.test(normalized)
}

export function getThemedToolIconColor(iconUrl?: string | null): string | null {
  if (!iconUrl) return null
  const normalized = iconUrl.trim().split('?')[0]
  if (ICON_COLOR_MAP[normalized]) return ICON_COLOR_MAP[normalized]
  const matched = CATEGORY_COLOR_MAP.find(([pattern]) => pattern.test(normalized))
  return matched ? matched[1] : null
}

export function getThemedToolIconStyle(iconUrl?: string | null): CSSProperties | undefined {
  const color = getThemedToolIconColor(iconUrl)
  if (!color) return undefined
  return { color }
}

interface ThemedToolIconProps {
  iconUrl: string
  className?: string
  style?: CSSProperties
}

export function ThemedToolIcon({ iconUrl, className, style }: ThemedToolIconProps) {
  const url = iconUrl.trim()
  return (
    <span
      aria-hidden
      className={clsx('inline-block bg-current', className)}
      style={{
        WebkitMaskImage: `url(${url})`,
        maskImage: `url(${url})`,
        WebkitMaskRepeat: 'no-repeat',
        maskRepeat: 'no-repeat',
        WebkitMaskPosition: 'center',
        maskPosition: 'center',
        WebkitMaskSize: 'contain',
        maskSize: 'contain',
        ...style,
      }}
    />
  )
}
