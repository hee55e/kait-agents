import { useCallback, useState } from 'react'
import {
  INITIAL_EXPANDED_SECTIONS,
  type ExpandedSections,
  type InspectorSectionKey,
} from '../model/types'

interface UseExpandedSectionsResult {
  expandedSections: ExpandedSections
  toggleSection: (section: InspectorSectionKey) => void
}

export function useExpandedSections(): UseExpandedSectionsResult {
  const [expandedSections, setExpandedSections] = useState<ExpandedSections>(INITIAL_EXPANDED_SECTIONS)

  const toggleSection = useCallback((section: InspectorSectionKey) => {
    setExpandedSections((prev) => ({
      ...prev,
      [section]: !prev[section],
    }))
  }, [])

  return { expandedSections, toggleSection }
}
