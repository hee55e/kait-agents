/**
 * useSegmentStyles - Hook for managing segment style customization
 *
 * Fetches user's CSS variable styles and presets from the API.
 * Applies custom CSS to the document for runtime styling.
 *
 * Usage:
 *   const {
 *     styles, schema, presets, loading,
 *     updateStyle, resetStyle, savePreset, applyPreset, deletePreset
 *   } = useSegmentStyles()
 */
import { useState, useEffect, useCallback, useRef } from 'react'
import { apiClient } from '../api/client'
import type {
  BuiltinPreset,
  SegmentStyle,
  StyleSchema,
  UserPreset,
} from '../api/executorConfig.contract'

export type {
  BuiltinPreset,
  SegmentStyle,
  StyleSchema,
  StyleSchemaResponse,
  StyleVariable,
  UserPreset,
  VariableGroup,
} from '../api/executorConfig.contract'

// ============================================================
// Types & Interfaces
// ============================================================

/** Hook return type */
export interface UseSegmentStylesReturn {
  styles: Record<string, SegmentStyle>
  schema: Record<string, StyleSchema>
  builtinPresets: Record<string, BuiltinPreset[]>
  userPresets: UserPreset[]
  loading: boolean
  error: string | null
  updateStyle: (typeName: string, style: Partial<SegmentStyle>) => Promise<boolean>
  resetStyle: (typeName: string) => Promise<boolean>
  savePreset: (preset: Omit<UserPreset, 'id'>) => Promise<UserPreset | null>
  applyPreset: (typeName: string, preset: BuiltinPreset | UserPreset) => Promise<boolean>
  deletePreset: (presetId: string) => Promise<boolean>
  getEffectiveVariables: (typeName: string) => Record<string, string>
  generateCss: (typeName: string, variables?: Record<string, string>) => string
}

// ============================================================
// Constants
// ============================================================

const STYLE_ELEMENT_ID = 'segment-custom-styles'

// ============================================================
// Hook Implementation
// ============================================================

export function useSegmentStyles(): UseSegmentStylesReturn {
  const [styles, setStyles] = useState<Record<string, SegmentStyle>>({})
  const [schema, setSchema] = useState<Record<string, StyleSchema>>({})
  const [builtinPresets, setBuiltinPresets] = useState<Record<string, BuiltinPreset[]>>({})
  const [userPresets, setUserPresets] = useState<UserPreset[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const styleElementRef = useRef<HTMLStyleElement | null>(null)

  // Create or get the style element for custom CSS injection
  const getOrCreateStyleElement = useCallback(() => {
    if (styleElementRef.current) return styleElementRef.current

    let el = document.getElementById(STYLE_ELEMENT_ID) as HTMLStyleElement
    if (!el) {
      el = document.createElement('style')
      el.id = STYLE_ELEMENT_ID
      document.head.appendChild(el)
    }
    styleElementRef.current = el
    return el
  }, [])

  // Generate CSS from variables and schema
  const generateCss = useCallback(
    (typeName: string, variables?: Record<string, string>): string => {
      const typeSchema = schema[typeName]
      if (!typeSchema) return ''

      const vars = variables || styles[typeName]?.variables || {}
      const customCss = styles[typeName]?.customCss || ''

      // Build CSS variable definitions
      const varDefs = Object.entries(vars)
        .map(([name, value]) => `  ${name}: ${value};`)
        .join('\n')

      // Wrap in a scoped selector
      const scopedVars = varDefs ? `.tool-call-block {\n${varDefs}\n}` : ''

      return [scopedVars, customCss].filter(Boolean).join('\n\n')
    },
    [schema, styles]
  )

  // Apply all styles to the document
  const applyAllStyles = useCallback(() => {
    const el = getOrCreateStyleElement()
    const allCss = Object.keys(styles)
      .map((typeName) => generateCss(typeName))
      .filter(Boolean)
      .join('\n\n')
    el.textContent = allCss
  }, [styles, generateCss, getOrCreateStyleElement])

  // Fetch schema, styles, and presets
  useEffect(() => {
    async function fetchData(): Promise<void> {
      try {
        setLoading(true)
        setError(null)

        // Fetch all in parallel
        const [schemaData, stylesData, presetsData] = await Promise.all([
          apiClient.getSegmentStyleSchema(),
          apiClient.getCurrentSegmentStyles(),
          apiClient.getStylePresets(),
        ])

        setSchema(schemaData.types || {})
        setStyles(stylesData.segment_styles || {})
        setBuiltinPresets(presetsData.builtin || {})
        setUserPresets(presetsData.user || [])
      } catch (err) {
        console.error('[useSegmentStyles] Error:', err)
        setError((err as Error).message)
      } finally {
        setLoading(false)
      }
    }

    fetchData()
  }, [])

  // Apply styles when they change
  useEffect(() => {
    if (!loading) {
      applyAllStyles()
    }
  }, [styles, loading, applyAllStyles])

  // Cleanup style element on unmount
  useEffect(() => {
    return () => {
      // Don't remove - other components may use it
    }
  }, [])

  // Get effective variables (user + defaults)
  const getEffectiveVariables = useCallback(
    (typeName: string): Record<string, string> => {
      const typeSchema = schema[typeName]
      if (!typeSchema) return {}

      // Build defaults from schema
      const defaults: Record<string, string> = {}
      for (const group of typeSchema.variable_groups) {
        for (const v of group.variables) {
          defaults[v.name] = v.default
        }
      }

      // Merge with user values
      const userVars = styles[typeName]?.variables || {}
      return { ...defaults, ...userVars }
    },
    [schema, styles]
  )

  // Update style for a segment type
  const updateStyle = useCallback(
    async (typeName: string, style: Partial<SegmentStyle>): Promise<boolean> => {
      try {
        const data = await apiClient.updateSegmentStyle(typeName, style)
        setStyles(data.segment_styles)
        return true
      } catch (err) {
        console.error('[useSegmentStyles] Update error:', err)
        throw err
      }
    },
    []
  )

  // Reset style to default
  const resetStyle = useCallback(async (typeName: string): Promise<boolean> => {
    try {
      const data = await apiClient.resetSegmentStyle(typeName)
      setStyles(data.segment_styles)
      return true
    } catch (err) {
      console.error('[useSegmentStyles] Reset error:', err)
      throw err
    }
  }, [])

  // Save a new preset
  const savePreset = useCallback(
    async (preset: Omit<UserPreset, 'id'>): Promise<UserPreset | null> => {
      try {
        const data = await apiClient.createStylePreset(preset)
        setUserPresets(data.presets)
        return data.preset
      } catch (err) {
        console.error('[useSegmentStyles] Save preset error:', err)
        throw err
      }
    },
    []
  )

  // Apply a preset (builtin or user)
  const applyPreset = useCallback(
    async (typeName: string, preset: BuiltinPreset | UserPreset): Promise<boolean> => {
      const style: Partial<SegmentStyle> = {
        variables: preset.variables,
        customCss: 'customCss' in preset ? preset.customCss : '',
      }
      return updateStyle(typeName, style)
    },
    [updateStyle]
  )

  // Delete a user preset
  const deletePreset = useCallback(async (presetId: string): Promise<boolean> => {
    try {
      const data = await apiClient.deleteStylePreset(presetId)
      setUserPresets(data.presets)
      return true
    } catch (err) {
      console.error('[useSegmentStyles] Delete preset error:', err)
      throw err
    }
  }, [])

  return {
    styles,
    schema,
    builtinPresets,
    userPresets,
    loading,
    error,
    updateStyle,
    resetStyle,
    savePreset,
    applyPreset,
    deletePreset,
    getEffectiveVariables,
    generateCss,
  }
}

export default useSegmentStyles
