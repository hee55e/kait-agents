import React, { useCallback, useState, useRef, useEffect } from 'react'
import { Check, Loader2, MessageSquare, Save } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import VisualizationSwitcher from './VisualizationSwitcher'
import { requestChatInputFocus } from '../chat/utils/chatInputFocus'
import { useGraphPipelineSync } from './hooks/useGraphPipelineSync'
import Tooltip from '../ui/Tooltip'
import { resolveSemanticIconComponent, type IconOverrideMap } from '../../icons/semanticIcons'
import type { TextureMode } from '../../theme/themeContract'

interface GraphToolbarProps {
  className?: string

  compact?: boolean
  aiOverride?: {
    ai_instance_id?: string
    name?: string
    cognitive_pipeline?: unknown
    [key: string]: unknown
  } | null
}

function GraphToolbar({ className, compact = false, aiOverride = null }: GraphToolbarProps) {
  const currentAI = useGraphStoreContext(
    useCallback((state: any) => (aiOverride ? aiOverride : state.currentAI), [aiOverride]),
    shallow
  )
  const { saveGraphPipeline } = useGraphPipelineSync({ currentAIOverride: currentAI || null })

  // Store Subscriptions
  const {
    edgeStyle,
    toggleEdgeStyle,
    openChatPanel,
    texture,
    iconOverrides,
  } = useGraphStoreContext((state) => ({
    edgeStyle: state.edgeStyle,
    toggleEdgeStyle: state.toggleEdgeStyle,
    openChatPanel: (state as any).openChatPanel,
    texture: (state as any).texture as TextureMode,
    iconOverrides: (state as any).iconOverrides as IconOverrideMap,
  }), shallow)

  const EdgeStyleIcon = resolveSemanticIconComponent('graph.toolbar.edge_style', texture, iconOverrides)

  // Local State for Save Operation
  const [saving, setSaving] = useState(false)
  const [saveSuccess, setSaveSuccess] = useState(false)
  const saveSuccessTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  // Cleanup timer on unmount
  useEffect(() => () => {
    if (saveSuccessTimerRef.current) clearTimeout(saveSuccessTimerRef.current)
  }, [])

  const handleSave = useCallback(async () => {
    if (!currentAI) return
    setSaving(true)
    setSaveSuccess(false)
    try {
      await saveGraphPipeline({ reason: 'toolbar' })
      setSaveSuccess(true)
      if (saveSuccessTimerRef.current) clearTimeout(saveSuccessTimerRef.current)
      saveSuccessTimerRef.current = setTimeout(() => setSaveSuccess(false), 3000)
    } catch (error) {
      console.error('Failed to save pipeline:', error)
      const err = error as { response?: { data?: { detail?: string } }; message?: string }
      alert(`Save Failed: ${err.response?.data?.detail || err.message}`)
    } finally {
      setSaving(false)
    }
  }, [currentAI, saveGraphPipeline])

  const handleOpenChat = useCallback(() => {
    openChatPanel()
    requestChatInputFocus({ source: 'graph_toolbar' })
  }, [openChatPanel])

  const edgeStyleLabel = edgeStyle === 'bezier' ? 'Curved Edge' : 'Angular Edge'
  const edgeStyleNextLabel = edgeStyle === 'bezier' ? 'Angular Edge' : 'Curved Edge'
  const edgeButtonTitle = `Edge Style · ${edgeStyleLabel} -> ${edgeStyleNextLabel}`

  return (
    <div className={`graph-toolbar flex gap-2 z-50 ${className || ''}`}>
      {!compact && (
        <>
          <Tooltip content={edgeButtonTitle} placement="bottom" offset={10}>
            <button
              type="button"
              onClick={toggleEdgeStyle}
              className={`${edgeStyle === 'bezier' ? 'btn-icon-active' : 'btn-icon'} graph-toolbar-icon-action`}
              title={edgeButtonTitle}
              aria-label={edgeButtonTitle}
            >
              <EdgeStyleIcon size={18} className={edgeStyle === 'bezier' ? '' : 'rotate-90'} />
            </button>
          </Tooltip>

          <VisualizationSwitcher />
        </>
      )}

      <button
        onClick={handleSave}
        disabled={saving || !currentAI}
        className={`${saveSuccess ? 'btn-success' : 'btn-secondary'} graph-toolbar-action graph-toolbar-action--save${compact ? ' graph-toolbar-action--compact' : ''}`}
        aria-label={saving ? 'Saving graph' : saveSuccess ? 'Graph saved' : 'Save graph'}
        title={saving ? 'Saving graph' : saveSuccess ? 'Graph saved' : 'Save graph'}
      >
        {saving ? <Loader2 size={16} className="animate-spin" /> : saveSuccess ? <Check size={16} /> : <Save size={16} />}
        <span className="graph-toolbar-label">{saving ? 'Saving...' : saveSuccess ? 'Saved!' : 'Save'}</span>
      </button>

      <button
        onClick={handleOpenChat}
        disabled={!currentAI}
        className={`btn-success graph-toolbar-action graph-toolbar-action--chat${compact ? ' graph-toolbar-action--compact' : ''}`}
        aria-label="Open graph chat"
        title="Open graph chat"
      >
        <MessageSquare size={16} />
        <span className="graph-toolbar-label">Chat</span>
      </button>
    </div>
  )
}

export default React.memo(GraphToolbar)
