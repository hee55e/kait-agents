import type { EdgeTypeInfo } from '../api/client'

const EDGE_COLOR_FALLBACK = 'var(--edge-linear)'

const sanitizeTypeName = (typeName: string): string => {
  const trimmed = (typeName || '').trim().toLowerCase()
  if (!trimmed) return 'linear'
  return trimmed.replace(/[^a-z0-9-]/g, '-')
}

export const edgeTypeToCssVarName = (typeName: string): string => {
  return `--edge-${sanitizeTypeName(typeName)}`
}

export const edgeTypeToCssVarValue = (typeName: string, fallback?: string): string => {
  const cssVar = edgeTypeToCssVarName(typeName)
  const finalFallback = fallback || EDGE_COLOR_FALLBACK
  return `var(${cssVar}, ${finalFallback})`
}

export const resolveEdgeTypeColor = (
  edgeType: Pick<EdgeTypeInfo, 'type_name' | 'color'> | string,
  fallback?: string
): string => {
  if (typeof edgeType === 'string') {
    return edgeTypeToCssVarValue(edgeType, fallback)
  }
  const resolvedFallback = edgeType.color || fallback || EDGE_COLOR_FALLBACK
  return edgeTypeToCssVarValue(edgeType.type_name, resolvedFallback)
}

export const applyEdgeTypeCssVars = (edgeTypes: EdgeTypeInfo[]): void => {
  if (typeof window === 'undefined') return
  const root = document.documentElement
  const computed = getComputedStyle(root)

  edgeTypes.forEach((edgeType) => {
    if (!edgeType.type_name || !edgeType.color) return
    const cssVar = edgeTypeToCssVarName(edgeType.type_name)
    const existing = computed.getPropertyValue(cssVar).trim()
    if (!existing) {
      root.style.setProperty(cssVar, edgeType.color)
    }
  })
}
