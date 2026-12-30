/**
 * useSelectionMode - Multi-selection mode hook
 *
 * Manages selection state for AI instances and processors in the sidebar.
 * Supports bulk selection, toggle all, and per-section selection modes.
 */

import { useState, useCallback } from 'react'

// ============================================================================
// Types
// ============================================================================

/**
 * Section types that support selection
 */
export type SelectionSection = 'aiInstances' | 'processors'

/**
 * Selection mode state per section
 */
export interface SelectionModeState {
  aiInstances: boolean
  processors: boolean
}

/**
 * Selected items state per section
 */
export interface SelectedItemsState {
  aiInstances: Set<string>
  processors: Set<string>
}

/**
 * Return type of useSelectionMode hook
 */
export interface UseSelectionModeReturn {
  /** Current selection mode per section */
  selectionMode: SelectionModeState
  /** Currently selected items per section */
  selectedItems: SelectedItemsState
  /** Toggle selection mode for a section */
  toggleSelectionMode: (section: SelectionSection) => void
  /** Toggle selection of a single item */
  toggleItemSelection: (section: SelectionSection, itemId: string) => void
  /** Toggle all items in a section */
  toggleSelectAll: <T>(
    section: SelectionSection,
    items: T[],
    getItemId: (item: T) => string
  ) => void
  /** Clear all selections in a section */
  clearSelection: (section: SelectionSection) => void
}

// ============================================================================
// Hook Implementation
// ============================================================================

/**
 * useSelectionMode - Multi-selection mode hook
 *
 * @returns Selection state and actions
 */
function useSelectionMode(): UseSelectionModeReturn {
  const [selectionMode, setSelectionMode] = useState<SelectionModeState>({
    aiInstances: false,
    processors: false,
  })

  const [selectedItems, setSelectedItems] = useState<SelectedItemsState>({
    aiInstances: new Set<string>(),
    processors: new Set<string>(),
  })

  // Toggle selection mode for a section
  const toggleSelectionMode = useCallback((section: SelectionSection): void => {
    setSelectionMode((prev) => ({
      ...prev,
      [section]: !prev[section],
    }))
    // Clear selections when exiting selection mode
    setSelectedItems((prev) => {
      if (prev[section].size > 0) {
        return {
          ...prev,
          [section]: new Set<string>(),
        }
      }
      return prev
    })
  }, [])

  // Toggle selection of a single item
  const toggleItemSelection = useCallback(
    (section: SelectionSection, itemId: string): void => {
      setSelectedItems((prev) => {
        const newSet = new Set(prev[section])
        if (newSet.has(itemId)) {
          newSet.delete(itemId)
        } else {
          newSet.add(itemId)
        }
        return {
          ...prev,
          [section]: newSet,
        }
      })
    },
    []
  )

  // Toggle all items in a section
  const toggleSelectAll = useCallback(
    <T>(
      section: SelectionSection,
      items: T[],
      getItemId: (item: T) => string
    ): void => {
      setSelectedItems((prev) => {
        const allSelected = items.every((item) =>
          prev[section].has(getItemId(item))
        )

        if (allSelected) {
          // Deselect all
          return {
            ...prev,
            [section]: new Set<string>(),
          }
        } else {
          // Select all
          const allIds = items.map(getItemId)
          return {
            ...prev,
            [section]: new Set(allIds),
          }
        }
      })
    },
    []
  )

  // Clear all selections in a section
  const clearSelection = useCallback((section: SelectionSection): void => {
    setSelectedItems((prev) => ({
      ...prev,
      [section]: new Set<string>(),
    }))
  }, [])

  return {
    selectionMode,
    selectedItems,
    toggleSelectionMode,
    toggleItemSelection,
    toggleSelectAll,
    clearSelection,
  }
}

export default useSelectionMode
