import { useCallback, useEffect, useMemo, useState } from 'react'

import { useTranslation } from '../../../locales'
import { getConnectorApiErrorMessage } from '../shared/apiError'
import { useConnectorFeedback } from '../shared/useConnectorFeedback'
import { fetchWorldBindingSet, fetchWorldBindingSets, fetchWorldCapabilities, executeWorldAction } from './worldApi'
import { WORLD_CAPABILITY_STATUSES } from './worldConstants'
import {
  buildEmptyEditorState,
  buildEditorState,
  buildRouteSelectionPayload,
} from './worldModel'
import type {
  WorldActionScope,
  WorldBindingSet,
  WorldCapabilityRow,
  WorldCapabilityStatus,
  WorldEditorState,
  WorldRoute,
} from './worldTypes'

interface WorldConnectorControllerOptions {
  onProcessorActivate?: (bindingSetName: string) => Promise<void> | void
}

export function useWorldConnectorController({ onProcessorActivate }: WorldConnectorControllerOptions = {}) {
  const { t } = useTranslation()
  const feedback = useConnectorFeedback()
  const { clearAll, showError, showSuccess } = feedback
  const [loading, setLoading] = useState(true)
  const [actionPending, setActionPending] = useState(false)
  const [bindingSets, setBindingSets] = useState<WorldBindingSet[]>([])
  const [runtimeBindingSet, setRuntimeBindingSet] = useState<WorldBindingSet | null>(null)
  const [selectedBindingSetName, setSelectedBindingSetName] = useState<string | null>(null)
  const [inspectedBindingSetName, setInspectedBindingSetName] = useState<string | null>(null)
  const [capabilityRows, setCapabilityRows] = useState<WorldCapabilityRow[]>([])
  const [editor, setEditor] = useState<WorldEditorState>(buildEmptyEditorState())

  const selectedBindingSet = useMemo(
    () => bindingSets.find((item) => item.name === selectedBindingSetName) || null,
    [bindingSets, selectedBindingSetName],
  )

  const capabilityCounts = useMemo(() => {
    const initialCounts = WORLD_CAPABILITY_STATUSES.reduce<Record<WorldCapabilityStatus, number>>((acc, status) => {
      acc[status] = 0
      return acc
    }, {} as Record<WorldCapabilityStatus, number>)

    return capabilityRows.reduce<Record<WorldCapabilityStatus, number>>((acc, row) => {
      acc[row.status] += 1
      return acc
    }, initialCounts)
  }, [capabilityRows])

  const routeRowsByPath = useMemo(() => {
    const map = new Map<WorldRoute, WorldCapabilityRow>()
    capabilityRows.forEach((row) => map.set(row.path, row))
    return map
  }, [capabilityRows])

  const loadPanel = useCallback(async (preferredBindingSetName?: string | null) => {
    setLoading(true)
    try {
      const [bindingSetList, runtimeCapabilities] = await Promise.all([
        fetchWorldBindingSets(),
        fetchWorldCapabilities(),
      ])
      setBindingSets(bindingSetList)
      setRuntimeBindingSet(runtimeCapabilities.bindingSet)

      const targetBindingSetName = preferredBindingSetName
        ?? runtimeCapabilities.bindingSet?.name
        ?? bindingSetList[0]?.name
        ?? null

      if (!targetBindingSetName) {
        setSelectedBindingSetName(null)
        setInspectedBindingSetName(runtimeCapabilities.bindingSet?.name || null)
        setCapabilityRows(runtimeCapabilities.rows)
        setEditor(buildEmptyEditorState(runtimeCapabilities.bindingSet))
        return
      }

      const [bindingSet, targetCapabilities] = await Promise.all([
        fetchWorldBindingSet(targetBindingSetName),
        targetBindingSetName === runtimeCapabilities.bindingSet?.name
          ? Promise.resolve(runtimeCapabilities)
          : fetchWorldCapabilities(targetBindingSetName),
      ])

      if (!bindingSet) {
        throw new Error(t('worldConnector.messages.selectFailed'))
      }

      setSelectedBindingSetName(bindingSet.name)
      setInspectedBindingSetName(targetCapabilities.bindingSet?.name || bindingSet.name)
      setCapabilityRows(targetCapabilities.rows)
      setEditor(buildEditorState(bindingSet, 'existing'))
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('worldConnector.messages.loadFailed')))
    } finally {
      setLoading(false)
    }
  }, [showError, t])

  useEffect(() => {
    void loadPanel()
  }, [loadPanel])

  const handleFieldChange = useCallback(<K extends keyof WorldEditorState>(
    key: K,
    value: WorldEditorState[K],
  ) => {
    setEditor((prev) => ({ ...prev, [key]: value }))
  }, [])

  const handleSelectRouteEngine = useCallback((route: WorldRoute, engineId: string | null) => {
    setEditor((prev) => ({
      ...prev,
      routeSelections: {
        ...prev.routeSelections,
        [route]: engineId,
      },
    }))
  }, [])

  const handleCreateNew = useCallback(() => {
    setSelectedBindingSetName(null)
    setEditor((prev) => {
      const template = selectedBindingSet || runtimeBindingSet
      if (template) {
        return {
          ...buildEditorState(template, 'new'),
          name: '',
          isDefault: false,
        }
      }

      return {
        ...prev,
        mode: 'new',
        name: '',
        isDefault: false,
      }
    })
  }, [runtimeBindingSet, selectedBindingSet])

  const handleSelectBindingSet = useCallback(async (bindingSetName: string) => {
    clearAll()
    await loadPanel(bindingSetName)
  }, [clearAll, loadPanel])

  const handleRefresh = useCallback(async () => {
    clearAll()
    await loadPanel(selectedBindingSetName)
  }, [clearAll, loadPanel, selectedBindingSetName])

  const handleSave = useCallback(async () => {
    const bindingSetName = editor.name.trim()
    if (!bindingSetName) {
      showError(t('worldConnector.messages.saveFailed'))
      return
    }

    try {
      setActionPending(true)
      clearAll()
      await executeWorldAction({
        action: 'upsert_binding_set',
        binding_set: bindingSetName,
        name: bindingSetName,
        display_name: editor.displayName.trim() || undefined,
        description: editor.description.trim() || undefined,
        route_selections: buildRouteSelectionPayload(editor.routeSelections),
        is_default: editor.isDefault,
        is_active: editor.isActive,
      })
      showSuccess(t('worldConnector.messages.saved'), 3000)
      await loadPanel(bindingSetName)
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('worldConnector.messages.saveFailed')))
    } finally {
      setActionPending(false)
    }
  }, [clearAll, editor, loadPanel, showError, showSuccess, t])

  const handleDelete = useCallback(async (bindingSetName: string) => {
    const shouldDelete = typeof window === 'undefined'
      ? true
      : window.confirm(t('worldConnector.messages.deleteConfirm', { name: bindingSetName }))

    if (!shouldDelete) return

    try {
      setActionPending(true)
      clearAll()
      await executeWorldAction({ action: 'delete_binding_set', binding_set: bindingSetName })
      showSuccess(t('worldConnector.messages.deleted'), 3000)
      await loadPanel()
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('worldConnector.messages.deleteFailed')))
    } finally {
      setActionPending(false)
    }
  }, [clearAll, loadPanel, showError, showSuccess, t])

  const handleActivate = useCallback(async (scope: WorldActionScope, bindingSetName: string) => {
    try {
      setActionPending(true)
      clearAll()
      if (scope === 'processor' && onProcessorActivate) {
        await onProcessorActivate(bindingSetName)
      } else {
        await executeWorldAction({
          action: 'activate_binding_set',
          binding_set: bindingSetName,
          scope,
        })
      }
      showSuccess(
        scope === 'user_default'
          ? t('worldConnector.messages.activatedUserDefault', { name: bindingSetName })
          : t('worldConnector.messages.activatedProcessor', { name: bindingSetName }),
        3000,
      )
      await loadPanel(bindingSetName)
    } catch (err) {
      showError(getConnectorApiErrorMessage(err, t('worldConnector.messages.activateFailed')))
    } finally {
      setActionPending(false)
    }
  }, [clearAll, loadPanel, onProcessorActivate, showError, showSuccess, t])

  return {
    feedback,
    loading,
    actionPending,
    bindingSets,
    runtimeBindingSet,
    selectedBindingSet,
    selectedBindingSetName,
    inspectedBindingSetName,
    capabilityRows,
    capabilityCounts,
    routeRowsByPath,
    editor,
    handleFieldChange,
    handleSelectRouteEngine,
    handleCreateNew,
    handleSelectBindingSet,
    handleRefresh,
    handleSave,
    handleDelete,
    handleActivate,
  }
}
