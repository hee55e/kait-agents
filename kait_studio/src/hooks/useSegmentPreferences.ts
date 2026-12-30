/**
 * useSegmentPreferences - Hook for managing segment template preferences
 *
 * Fetches user's segment template preferences from the API and applies them
 * to the segment registry.
 *
 * Usage:
 *   const { preferences, schema, loading, updatePreference, resetPreference } = useSegmentPreferences()
 */
import { useState, useEffect, useCallback } from 'react'
import { segmentRegistry } from '../components/chat/blocks/registry/index'
import { apiClient } from '../api/client'
import type {
  SegmentPreferences,
  SegmentTemplateSchema,
} from '../api/executorConfig.contract'

export type {
  SegmentPreferences,
  SegmentTemplateSchema,
  SegmentTypeDefinition,
  TemplateOption,
} from '../api/executorConfig.contract'

// ============================================================
// Types & Interfaces
// ============================================================

/** Hook return type */
export interface UseSegmentPreferencesReturn {
  preferences: SegmentPreferences
  schema: SegmentTemplateSchema | null
  loading: boolean
  error: string | null
  updatePreference: (typeName: string, templateName: string) => Promise<boolean>
  resetPreference: (typeName: string) => Promise<boolean>
  getEffectiveTemplate: (typeName: string) => string | null
}

// ============================================================
// Constants
// ============================================================

// ============================================================
// Hook Implementation
// ============================================================

export function useSegmentPreferences(): UseSegmentPreferencesReturn {
  const [preferences, setPreferences] = useState<SegmentPreferences>({})
  const [schema, setSchema] = useState<SegmentTemplateSchema | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  // Fetch schema and current preferences
  useEffect(() => {
    async function fetchData(): Promise<void> {
      try {
        setLoading(true)
        setError(null)

        // Fetch both in parallel
        const [schemaData, currentData] = await Promise.all([
          apiClient.getSegmentTemplateSchema(),
          apiClient.getCurrentSegmentTemplates(),
        ])

        setSchema(schemaData)
        setPreferences(currentData.segment_templates || {})

        // Apply preferences to registry
        segmentRegistry.setUserPreferences(currentData.segment_templates || {})
      } catch (err) {
        console.error('[useSegmentPreferences] Error:', err)
        setError((err as Error).message)
      } finally {
        setLoading(false)
      }
    }

    fetchData()
  }, [])

  // Update a single preference
  const updatePreference = useCallback(
    async (typeName: string, templateName: string): Promise<boolean> => {
      try {
        const data = await apiClient.updateSegmentTemplates({
          [typeName]: templateName,
        })
        setPreferences(data.segment_templates)

        // Apply to registry
        segmentRegistry.setUserPreferences(data.segment_templates)

        return true
      } catch (err) {
        console.error('[useSegmentPreferences] Update error:', err)
        throw err
      }
    },
    []
  )

  // Reset a single preference to default
  const resetPreference = useCallback(async (typeName: string): Promise<boolean> => {
    try {
      const data = await apiClient.resetSegmentTemplate(typeName)
      setPreferences(data.segment_templates)

      // Apply to registry
      segmentRegistry.setUserPreferences(data.segment_templates)

      return true
    } catch (err) {
      console.error('[useSegmentPreferences] Reset error:', err)
      throw err
    }
  }, [])

  // Get effective template for a type (considering user preference)
  const getEffectiveTemplate = useCallback(
    (typeName: string): string | null => {
      if (preferences[typeName]) {
        return preferences[typeName]
      }
      // Return default from schema
      return schema?.types?.[typeName]?.default_template || null
    },
    [preferences, schema]
  )

  return {
    preferences,
    schema,
    loading,
    error,
    updatePreference,
    resetPreference,
    getEffectiveTemplate,
  }
}

export default useSegmentPreferences
