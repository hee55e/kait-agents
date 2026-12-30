import type { BlockManifest, BlockProps } from './types'
import { findCanonicalFileDiff } from '../../../../utils/diff'

export function getUserPreferenceKey(
  blockType: string,
  block: BlockProps,
  manifest: BlockManifest | undefined
): string {
  if (blockType === 'tool_call' && findCanonicalFileDiff(block.result)) {
    return `${blockType}:file_diff`
  }
  if (manifest?.subtype_routing) {
    const field = manifest.subtype_routing.field
    const value = resolveSubtypeValue(blockType, field, block)
    if (value && typeof value === 'string') {
      return `${blockType}:${value}`
    }
  }
  return blockType
}

export function shouldApplyTemplatePreference(
  blockType: string,
  manifest: BlockManifest,
  block: BlockProps,
  templateName: string | undefined
): boolean {
  if (!templateName) return false
  const templateConfig = manifest.templates?.[templateName]
  if (!templateConfig) return false
  if (!templateConfig.match) return true
  return templateMatchConfigMatchesBlock(blockType, block, templateConfig.match)
}

export function resolveTemplateName(manifest: BlockManifest, block: BlockProps): string {
  if (block.type === 'tool_call' && manifest.templates?.diff && findCanonicalFileDiff(block.result)) {
    return 'diff'
  }

  const routing = manifest.subtype_routing
  if (routing) {
    const statusTemplate = resolveStatusTemplate(routing.status_routes, block.status, manifest)
    if (statusTemplate) {
      return statusTemplate
    }

    const field = routing.field
    const value = resolveSubtypeValue(block.type || manifest.type || '', field, block)

    if (value && routing.routes) {
      const matchedTemplate = resolveRouteTemplate(routing.routes, value, manifest)
      if (matchedTemplate) {
        return matchedTemplate
      }
    }

    const fallbackField = routing.fallback_field
    const fallbackValue = fallbackField
      ? (typeof block[fallbackField] === 'string'
        ? (block[fallbackField] as string).trim()
        : (block[fallbackField] as string | undefined))
      : undefined
    if (fallbackValue && routing.fallback_routes) {
      const fallbackTemplate = resolveRouteTemplate(routing.fallback_routes, fallbackValue, manifest)
      if (fallbackTemplate) {
        return fallbackTemplate
      }
    }

    const matchTemplate = resolveMatchTemplate(
      manifest,
      field,
      value,
      fallbackField,
      fallbackValue
    )
    if (matchTemplate) {
      return matchTemplate
    }
  }

  for (const [name, config] of Object.entries(manifest.templates || {})) {
    if (config.default) return name
  }

  const templateNames = Object.keys(manifest.templates || {})
  return templateNames[0] || 'default'
}

function templateMatchConfigMatchesBlock(
  blockType: string,
  block: BlockProps,
  match: Record<string, string[]>
): boolean {
  return Object.entries(match).every(([field, matchValues]) => {
    const value = resolveSubtypeValue(blockType, field, block)
    if (!value) return false
    const normalizedValue = value.toLowerCase()
    return matchValues.some((matchValue) => {
      const normalizedMatchValue = matchValue.toLowerCase()
      return matchValue === value || normalizedMatchValue === normalizedValue
    })
  })
}

function resolveStatusTemplate(
  statusRoutes: Record<string, string> | undefined,
  status: string | undefined,
  manifest: BlockManifest
): string | null {
  if (!statusRoutes || !status) return null
  const statusTemplate = statusRoutes[status]
  if (statusTemplate && manifest.templates?.[statusTemplate]) {
    return statusTemplate
  }
  return null
}

function resolveMatchTemplate(
  manifest: BlockManifest,
  field: string,
  value: string | undefined,
  fallbackField: string | undefined,
  fallbackValue: string | undefined
): string | null {
  for (const [name, config] of Object.entries(manifest.templates || {})) {
    if (!config.match) {
      continue
    }
    if (value) {
      const matchValues = config.match[field]
      if (matchValues && matchValues.includes(value)) {
        return name
      }
    }
    if (fallbackValue && fallbackField) {
      const fallbackMatchValues = config.match[fallbackField]
      if (fallbackMatchValues && fallbackMatchValues.includes(fallbackValue)) {
        return name
      }
    }
  }
  return null
}

function resolveRouteTemplate(
  routes: Record<string, string>,
  value: string,
  manifest: BlockManifest
): string | null {
  const exact = routes[value]
  if (exact && manifest.templates?.[exact]) {
    return exact
  }

  const normalizedValue = value.toLowerCase()
  const normalizedExact = routes[normalizedValue]
  if (normalizedExact && manifest.templates?.[normalizedExact]) {
    return normalizedExact
  }

  for (const [routeKey, template] of Object.entries(routes)) {
    if (routeKey.includes('*')) continue
    if (!manifest.templates?.[template]) continue
    if (routeKey.toLowerCase() === normalizedValue) {
      return template
    }
  }

  for (const [pattern, template] of Object.entries(routes)) {
    if (!pattern.includes('*')) continue
    if (!manifest.templates?.[template]) continue
    if (matchesWildcard(pattern, normalizedValue)) {
      return template
    }
  }

  return null
}

function matchesWildcard(pattern: string, normalizedValue: string): boolean {
  const normalizedPattern = pattern.toLowerCase()
  const escaped = normalizedPattern.replace(/[.+?^${}()|[\]\\]/g, '\\$&')
  const regex = new RegExp(`^${escaped.replace(/\*/g, '.*')}$`)
  return regex.test(normalizedValue)
}

function resolveSubtypeValue(blockType: string, field: string, block: BlockProps): string | undefined {
  const rawValue = block[field]
  const value = typeof rawValue === 'string' ? rawValue.trim() : undefined
  if (blockType === 'native_tool_call' && field === 'toolName') {
    return resolveNativeToolPresentationName(block, value)
  }

  if (blockType !== 'tool_call' || field !== 'toolName') {
    return value
  }

  return value
}

function resolveNativeToolPresentationName(
  block: BlockProps,
  value: string | undefined
): string | undefined {
  const provider = typeof block.provider === 'string' ? block.provider.trim().toLowerCase() : ''
  const nativeToolProvider =
    typeof block.nativeToolProvider === 'string'
      ? block.nativeToolProvider.trim().toLowerCase()
      : ''

  if (value === 'google_search' && provider !== 'gemini' && provider !== 'google' && nativeToolProvider !== 'gemini') {
    return 'web_search'
  }

  return value
}
