import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react'
import { shallow } from 'zustand/shallow'

import type useTranslation from '../../../locales'
import useStore from '../../../stores/useStore'
import { useViewportLocalBinding } from '../../viewport/ViewportLocalProvider'
import { extractTraces, type Trace, type TraceNode, type ViewMode } from '../trace'
import { buildTraceSummary, type TraceSummaryChip } from './traceSummary'
import { resolveEffectiveSelectedTraceId, resolveSelectedNodeById } from './selection'
import { useDebugPanelSessionData } from './useDebugPanelSessionData'

type TranslationFn = ReturnType<typeof useTranslation>['t']

interface UseDebugPanelModelParams {
  canvasBindMode?: 'global' | 'pinned'
  canvasTargetAiId?: string
  t: TranslationFn
}

interface StoreState {
  chatMessages: unknown[]
  chatMessagesBySession: Record<string, unknown[]>
  chatSubscriptions: Record<string, { aiInstanceId?: string; lastUpdatedAt?: number }>
  chatSubscriptionOrder: string[]
  activeSessionKey: string
  sessionId: string | null
}

type TabId = 'timeline' | 'inspector'

function useDebugPanelScope({
  canvasBindMode,
  canvasTargetAiId,
}: Pick<UseDebugPanelModelParams, 'canvasBindMode' | 'canvasTargetAiId'>) {
  const localBinding = useViewportLocalBinding()
  const effectiveCanvasBindMode: 'global' | 'pinned' = (
    canvasBindMode ?? localBinding.bindMode
  ) === 'pinned'
    ? 'pinned'
    : 'global'
  const effectiveCanvasTargetAiId =
    typeof (canvasTargetAiId || localBinding.aiId) === 'string'
      ? String(canvasTargetAiId || localBinding.aiId).trim()
      : ''

  return {
    isCanvasPinned: effectiveCanvasBindMode === 'pinned' && effectiveCanvasTargetAiId.length > 0,
    targetAiId: effectiveCanvasTargetAiId,
  }
}

function useDebugTraceData(params: {
  isCanvasPinned: boolean
  targetAiId: string
  viewMode: ViewMode
}) {
  const store = useStore(
    (state: StoreState) => ({
      activeSessionKey: state.activeSessionKey,
      chatMessages: state.chatMessages,
      chatMessagesBySession: state.chatMessagesBySession,
      chatSubscriptionOrder: state.chatSubscriptionOrder,
      chatSubscriptions: state.chatSubscriptions,
      sessionId: state.sessionId,
    }),
    shallow
  )
  const { messages, scopedSessionKey } = useDebugPanelSessionData({
    activeSessionKey: store.activeSessionKey,
    chatMessages: store.chatMessages,
    chatMessagesBySession: store.chatMessagesBySession,
    chatSubscriptionOrder: store.chatSubscriptionOrder,
    chatSubscriptions: store.chatSubscriptions,
    isCanvasPinned: params.isCanvasPinned,
    sessionId: store.sessionId,
    targetAiId: params.targetAiId,
  })
  const traceNamespace = useMemo(
    () => scopedSessionKey || store.sessionId || 'default',
    [scopedSessionKey, store.sessionId]
  )
  const previousTracesRef = useRef<Trace[]>([])
  const traces = useMemo(
    () => extractTraces(
      messages as Parameters<typeof extractTraces>[0],
      params.viewMode,
      traceNamespace,
      previousTracesRef.current
    ),
    [messages, params.viewMode, traceNamespace]
  )

  useEffect(() => {
    previousTracesRef.current = traces
  }, [traces])

  return {
    scopedSessionKey,
    storeSessionId: store.sessionId,
    traces,
  }
}

function useTraceSelectionState(scopedSessionKey: string, traces: Trace[]) {
  const [manualSelectedTraceId, setManualSelectedTraceId] = useState<string | null>(null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [autoFollow, setAutoFollow] = useState(true)
  const prevSessionKeyRef = useRef<string>(scopedSessionKey)

  useResetSelectionOnSessionChange(scopedSessionKey, prevSessionKeyRef, setSelectedNodeId, setManualSelectedTraceId, setAutoFollow)

  const selectedTraceId = useMemo(
    () => resolveEffectiveSelectedTraceId({
      autoFollow,
      selectedTraceId: manualSelectedTraceId,
      traces,
    }),
    [autoFollow, manualSelectedTraceId, traces]
  )
  const selectedTrace = useMemo(
    () => traces.find((trace) => trace.id === selectedTraceId) || null,
    [traces, selectedTraceId]
  )
  const selectedNode = useMemo(
    () => resolveSelectedNodeById(selectedNodeId, selectedTrace),
    [selectedNodeId, selectedTrace]
  )
  const handleTraceChange = useCallback((newId: string | null) => {
    setManualSelectedTraceId(newId)
    setSelectedNodeId(null)
    if (newId && traces.length > 0) {
      setAutoFollow(newId === traces[traces.length - 1].id)
    } else if (!newId) {
      setAutoFollow(false)
    }
  }, [traces])
  const handleSelectNode = useCallback((node: TraceNode | null) => {
    setSelectedNodeId(node?.id || null)
  }, [])
  const toggleAutoFollow = useCallback(() => {
    setAutoFollow((prev) => !prev)
  }, [])

  return {
    autoFollow,
    handleTraceChange,
    selectedNode,
    selectedTrace,
    selectedTraceId,
    setSelectedNode: handleSelectNode,
    toggleAutoFollow,
  }
}

function useResetSelectionOnSessionChange(
  activeSessionKey: string,
  prevSessionKeyRef: MutableRefObject<string>,
  setSelectedNodeId: (id: string | null) => void,
  setSelectedTraceId: (id: string | null) => void,
  setAutoFollow: (value: boolean) => void
) {
  useEffect(() => {
    if (prevSessionKeyRef.current === activeSessionKey) return
    prevSessionKeyRef.current = activeSessionKey
    setSelectedNodeId(null)
    setSelectedTraceId(null)
    setAutoFollow(true)
  }, [activeSessionKey, prevSessionKeyRef, setAutoFollow, setSelectedNodeId, setSelectedTraceId])
}

export function useDebugPanelModel({
  canvasBindMode,
  canvasTargetAiId,
  t,
}: UseDebugPanelModelParams) {
  const [activeTab, setActiveTab] = useState<TabId>('timeline')
  const [viewMode, setViewMode] = useState<ViewMode>('graph')
  const { isCanvasPinned, targetAiId } = useDebugPanelScope({ canvasBindMode, canvasTargetAiId })
  const { scopedSessionKey, traces } = useDebugTraceData({ isCanvasPinned, targetAiId, viewMode })
  const selection = useTraceSelectionState(scopedSessionKey, traces)
  const traceSummary: TraceSummaryChip[] = useMemo(() => buildTraceSummary(selection.selectedTrace, t), [selection.selectedTrace, t])

  return {
    activeTab,
    autoFollow: selection.autoFollow,
    handleTraceChange: selection.handleTraceChange,
    selectedNode: selection.selectedNode,
    selectedTrace: selection.selectedTrace,
    selectedTraceId: selection.selectedTraceId,
    setActiveTab,
    setSelectedNode: selection.setSelectedNode,
    setViewMode,
    toggleAutoFollow: selection.toggleAutoFollow,
    traceSummary,
    traces,
    viewMode,
  }
}
