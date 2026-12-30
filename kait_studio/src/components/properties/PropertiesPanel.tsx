import { Copy, Settings, Trash2, X, ArrowRight, Sparkles, List } from 'lucide-react'
import { useEffect, useMemo, useState, useCallback, useRef } from 'react'
import { shallow } from 'zustand/shallow'
import clsx from 'clsx'
import apiClient from '../../api/client'
import useStore from '../../stores/useStore'
import EdgePropertiesPanel from '../edges/EdgePropertiesPanel'
import { EdgeCreatorPanel } from '../edges'
import { ConfirmModal, useConfirm } from '../ui'
import PropertySection from './PropertySection'
import {
  BasicSection,
  ToolConfigSection,
  LLMConfigSection,
  ProcessorRefSection,
} from './sections'
import GenerativeFieldRenderer from './GenerativeFieldRenderer'
import { getFieldsForNodeType } from './utils/fieldPriority'
import { useTranslation } from '../../locales'

/** View mode type */
type ViewMode = 'smart' | 'full'

/** Provider type */
interface Provider {
  provider: string
  display_name: string
}

/** Supported model */
interface SupportedModel {
  id: string
  display_name?: string
  supports?: string[]
  context_window?: number
}

/** Provider schema */
interface ProviderSchema {
  provider?: string
  auth_mode?: string | null
  supported_models?: SupportedModel[]
  config_options?: unknown[]
}

/** Node schema segment option */
interface SegmentOption {
  key: string
  label: string
  description?: string
  default?: boolean
}

/** Node schema segment config */
interface SegmentConfig {
  segment_type?: string
  response_segments?: SegmentOption[]
}

/** Node schema */
interface NodeSchema {
  config_options?: unknown[]
  segment_config?: SegmentConfig
  expression_guide?: {
    expressions: Array<{
      pattern: string
      description?: string
    }>
  }
}

/** Tool manifest inputs */
interface ToolInputs {
  properties?: Record<string, {
    type?: string
    description?: string
    default?: unknown
  }>
  required?: string[]
}

/** Tool manifest */
interface ToolManifest {
  name?: string
  inputs?: ToolInputs
}

/** Tool type */
interface Tool {
  name: string
  display_name?: string
  inputs?: ToolInputs
}

/** Processor type */
interface Processor {
  processor_id: string
  name: string
  processor_type: string
  description?: string
}

/** LLM config */
interface LLMConfig {
  provider?: string
  model?: string
  [key: string]: unknown
}

/** Node data */
interface NodeData {
  nodeType?: string
  processorId?: string
  processorType?: string
  label?: string
  isEntry?: boolean
  tool_name?: string
  tool_config?: Record<string, unknown>
  llm_config?: LLMConfig
  llmConfig?: Record<string, unknown>
  toolConfig?: Record<string, unknown>
  [key: string]: unknown
}

/** Graph node */
interface GraphNode {
  id: string
  type?: string
  data: NodeData
}

/** Graph edge */
interface GraphEdge {
  id: string
  source: string
  target: string
  [key: string]: unknown
}

/** Expanded sections state */
interface ExpandedSections {
  basic: boolean
  config: boolean
  advanced: boolean
  awaiting: boolean
}

/** Store state slice */
interface StoreState {
  selectedNode: GraphNode | null
  selectedEdge: GraphEdge | null
  updateNode: (nodeId: string, data: Partial<NodeData>) => void
  removeNode: (nodeId: string) => void
  propertiesPanelOpen: boolean
  togglePropertiesPanel: () => void
  processors: Processor[]
  tools: Tool[]
  nodes: GraphNode[]
  edges: GraphEdge[]
  addEdgeWithType: (connection: { source: string; target: string }, edgeType: string) => void
  removeEdge: (edgeId: string) => void
}

/** Component props */
interface PropertiesPanelProps {
  width?: number
  onClose?: () => void
}

/**
 * Properties Panel
 *
 * Select된 노드 또는 엣지의 속성을 Edit
 */
function PropertiesPanel({ width = 320, onClose }: PropertiesPanelProps) {
  const { t } = useTranslation()
  // Granular subscription for selected items to minimize re-renders
  const selectedNode = useStore((state) => (state as any).selectedNode, shallow)
  const selectedEdge = useStore((state) => (state as any).selectedEdge, shallow)

  const {
    updateNode,
    removeNode,
    propertiesPanelOpen,
    togglePropertiesPanel,
    processors,
    tools,
    edges,
    addEdgeWithType,
    removeEdge,
    nodeMetaMap,
  } = useStore((state) => ({
    updateNode: (state as any).updateNode,
    removeNode: (state as any).removeNode,
    propertiesPanelOpen: (state as any).propertiesPanelOpen,
    togglePropertiesPanel: (state as any).togglePropertiesPanel,
    processors: (state as any).processors,
    tools: (state as any).tools,
    edges: (state as any).edges,
    addEdgeWithType: (state as any).addEdgeWithType,
    removeEdge: (state as any).removeEdge,
    nodeMetaMap: (state as any).nodeMetaMap,
  }), shallow)

  const [localData, setLocalData] = useState<NodeData>({})
  const localDataRef = useRef<NodeData>({})
  const [manifest, setManifest] = useState<ToolManifest | null>(null)
  const [loadingManifest, setLoadingManifest] = useState(false)
  const [expandedSections, setExpandedSections] = useState<ExpandedSections>({
    basic: true,
    config: true,
    advanced: false,
    awaiting: true,
  })

  // View mode: 'smart' shows AI-prioritized fields, 'full' shows all sections
  const [viewMode, setViewMode] = useState<ViewMode>('full')

  // Provider 관련 상태
  const [providers, setProviders] = useState<Provider[]>([])
  const [providersLoaded, setProvidersLoaded] = useState(false)
  const [providerSchema, setProviderSchema] = useState<ProviderSchema | null>(null)
  const [loadingSchema, setLoadingSchema] = useState(false)

  // Node Schema 상태
  const [nodeSchema, setNodeSchema] = useState<NodeSchema | null>(null)

  // Delete Confirm 모달
  const [confirmDelete, confirmModalProps] = useConfirm()

  // 엣지 Create 패널 상태
  const [showEdgeCreator, setShowEdgeCreator] = useState(false)
  const [awaitCandidate, setAwaitCandidate] = useState('')

  // 초기 프로바이더 목록 로드
  useEffect(() => {
    apiClient.listProviders()
      .then((response) => {
        // Backend returns { providers: [...] }
        const res = response as unknown as { providers?: Array<{ provider?: string; name?: string; display_name?: string }> }
        const providerList = res.providers || []
        const mapped = providerList.map((p) => ({
          provider: p.provider || p.name || "",
          display_name: p.display_name || p.provider || p.name || ""
        }))
        setProviders(mapped)
        setProvidersLoaded(true)
      })
      .catch(() => {
        setProviders([])
        setProvidersLoaded(true)
      })
  }, [])

  // Select된 노드가 변경되면 로컬 데이터 업데이트
  useEffect(() => {
    if (selectedNode) {
      const data = (selectedNode as any)?.data || {}
      localDataRef.current = data
      setLocalData(data)

      // Tool 노드의 경우 manifest 로드
      if (data.nodeType === 'tool_node' && data.tool_name) {
        const toolFromStore = tools.find((t: any) => t.name === data.tool_name)
        if (toolFromStore) {
          setManifest(toolFromStore as ToolManifest)
        } else {
          setLoadingManifest(true)
          apiClient.getToolManifest(data.tool_name)
            .then((m) => setManifest(m as unknown as ToolManifest))
            .catch(() => setManifest(null))
            .finally(() => setLoadingManifest(false))
        }
      } else {
        setManifest(null)
      }

      // LLM 노드의 경우 Provider Schema 로드
      if (data.nodeType === 'llm_node' && data.llm_config?.provider) {
        const selectedModel = (
          typeof data.llm_config?.model === 'string' && data.llm_config.model.trim()
            ? data.llm_config.model.trim()
            : typeof data.llm_config?.model_override === 'string' && data.llm_config.model_override.trim()
              ? data.llm_config.model_override.trim()
              : null
        )
        const selectedAuthMode =
          typeof data.llm_config?.auth_mode === 'string' && data.llm_config.auth_mode.trim()
            ? data.llm_config.auth_mode.trim()
            : null
        setLoadingSchema(true)
        apiClient.getProviderSchema(data.llm_config.provider, selectedModel, selectedAuthMode)
          .then((s) => setProviderSchema(s as unknown as ProviderSchema))
          .catch(() => setProviderSchema(null))
          .finally(() => setLoadingSchema(false))
      } else {
        setProviderSchema(null)
      }

      // 인라인 노드의 경우 Node Schema 로드
      const inlineNodeTypes = ['llm_node', 'tool_node', 'api_node', 'script_node', 'merge_node']
      if (inlineNodeTypes.includes(data.nodeType || '') && !data.processorId) {
        apiClient.getNodeSchema(data.nodeType || '')
          .then((s) => setNodeSchema(s as unknown as NodeSchema))
          .catch(() => setNodeSchema(null))
      } else {
        setNodeSchema(null)
      }
    }
    setAwaitCandidate('')
  }, [selectedNode, tools])

  useEffect(() => {
    localDataRef.current = localData
  }, [localData])

  // Provider 변경시 Schema 다시 로드
  useEffect(() => {
    const provider = localData.llm_config?.provider
    const selectedModel = (
      typeof localData.llm_config?.model === 'string' && localData.llm_config.model.trim()
        ? localData.llm_config.model.trim()
        : typeof localData.llm_config?.model_override === 'string' && localData.llm_config.model_override.trim()
          ? localData.llm_config.model_override.trim()
          : null
    )
    const selectedAuthMode =
      typeof localData.llm_config?.auth_mode === 'string' && localData.llm_config.auth_mode.trim()
        ? localData.llm_config.auth_mode.trim()
        : null
    const loadedModel =
      (providerSchema as any)?.model_verification?.selected_model ??
      null
    const loadedAuthMode = providerSchema?.auth_mode ?? null
    if (localData.nodeType === 'llm_node' && provider && selectedNode) {
      if (providerSchema?.provider === provider && loadedModel === selectedModel && loadedAuthMode === selectedAuthMode) return

      setLoadingSchema(true)
      apiClient.getProviderSchema(provider, selectedModel, selectedAuthMode)
        .then((s) => setProviderSchema(s as unknown as ProviderSchema))
        .catch(() => setProviderSchema(null))
        .finally(() => setLoadingSchema(false))
    }
  }, [
    localData.llm_config?.provider,
    localData.llm_config?.model,
    localData.llm_config?.model_override,
    localData.llm_config?.auth_mode,
    selectedNode,
    providerSchema?.provider,
    (providerSchema as any)?.model_verification?.selected_model,
    providerSchema?.auth_mode,
  ])

  // Tool 변경시 Manifest 다시 로드
  useEffect(() => {
    const toolName = localData.tool_name
    if (localData.nodeType === 'tool_node' && toolName && selectedNode) {
      if (manifest?.name === toolName || loadingManifest) return

      const toolFromStore = tools.find((t: any) => t.name === toolName)
      if (toolFromStore) {
        setManifest(toolFromStore as ToolManifest)
        return
      }

      setLoadingManifest(true)
      apiClient.getToolManifest(toolName)
        .then((m) => setManifest(m as unknown as ToolManifest))
        .catch(() => setManifest(null))
        .finally(() => setLoadingManifest(false))
    } else if (localData.nodeType === 'tool_node' && !toolName) {
      setManifest(null)
    }
  }, [localData.tool_name, selectedNode, tools, manifest?.name, loadingManifest])

  // 필드 업데이트 (Optimized: Stable callback)
  const handleChange = useCallback((field: string, value: unknown) => {
    if (!selectedNode) return

    const currentData = localDataRef.current
    if (currentData[field] === value) return

    const nextLocalData = { ...currentData, [field]: value }
    localDataRef.current = nextLocalData
    setLocalData(nextLocalData)

    // Update store directly (Zustand update is outside react render cycle)
    updateNode(selectedNode.id, { [field]: value })
  }, [selectedNode?.id, updateNode])

  // 여러 필드 한번에 업데이트
  const handleBatchChange = useCallback((updates: Record<string, unknown>) => {
    if (!selectedNode) return

    const nextLocalData = { ...localDataRef.current, ...updates }
    localDataRef.current = nextLocalData
    setLocalData(nextLocalData)
    updateNode(selectedNode.id, updates)
  }, [selectedNode?.id, updateNode])

  // 중첩 필드 업데이트
  const handleNestedChange = useCallback((parent: string, field: string, value: unknown) => {
    if (!selectedNode) return

    const currentData = localDataRef.current
    const parentData = (currentData[parent] as Record<string, unknown>) || {}
    if (parentData[field] === value) return

    const newParentData = { ...parentData, [field]: value }
    const nextLocalData = { ...currentData, [parent]: newParentData }
    localDataRef.current = nextLocalData
    setLocalData(nextLocalData)
    updateNode(selectedNode.id, { [parent]: newParentData })
  }, [selectedNode?.id, updateNode])

  const handleReplaceNestedObject = useCallback((parent: string, nextValue: Record<string, unknown>) => {
    if (!selectedNode) return
    const normalizedValue = nextValue || {}
    const nextLocalData = { ...localDataRef.current, [parent]: normalizedValue }
    localDataRef.current = nextLocalData
    setLocalData(nextLocalData)
    updateNode(selectedNode.id, { [parent]: normalizedValue })
  }, [selectedNode?.id, updateNode])

  // 엔트리 포인트 토글
  const handleToggleEntry = useCallback(() => {
    const newIsEntry = !localData.isEntry

    if (newIsEntry && selectedNode) {
      const allNodes = (useStore.getState() as any).nodes as GraphNode[]
      allNodes.forEach((node) => {
        if (node.data.isEntry && node.id !== selectedNode.id) {
          updateNode(node.id, { isEntry: false })
        }
      })
    }

    handleChange('isEntry', newIsEntry)
  }, [handleChange, localData.isEntry, selectedNode, updateNode])

  // Delete node
  const handleDelete = useCallback(async () => {
    if (!selectedNode) return

    const confirmed = await confirmDelete({
      title: t('properties.panel.deleteNodeTitle'),
      message: t('properties.panel.deleteNodeMessage', { name: String(localData.label || selectedNode.type || selectedNode.id) }),
      variant: 'danger',
      confirmText: t('common.delete'),
      cancelText: t('common.cancel'),
    })

    if (confirmed) {
      removeNode(selectedNode.id)
    }
  }, [selectedNode, localData.label, confirmDelete, removeNode, t])

  const awaitEdgeGroups = useMemo(() => {
    if (!selectedNode) return []
    const groups = new Map<string, { nodeId: string; label: string; edgeIds: string[] }>()
    edges.forEach((edge: any) => {
      const edgeType = (edge as any).data?.edgeType
      if (edgeType !== 'await' || edge.target !== selectedNode.id) return
      const sourceId = edge.source
      if (!sourceId) return
      const label = nodeMetaMap[sourceId]?.label || sourceId
      const existing = groups.get(sourceId)
      if (existing) {
        existing.edgeIds.push(edge.id)
      } else {
        groups.set(sourceId, { nodeId: sourceId, label, edgeIds: [edge.id] })
      }
    })
    return Array.from(groups.values()).sort((a, b) => a.label.localeCompare(b.label))
  }, [edges, nodeMetaMap, selectedNode])

  const availableAwaitSources = useMemo(() => {
    if (!selectedNode) return []
    const existing = new Set(awaitEdgeGroups.map((group) => group.nodeId))
    return Object.entries(nodeMetaMap)
      .filter(([nodeId]) => nodeId !== selectedNode.id && !existing.has(nodeId))
      .map(([nodeId, meta]) => ({ id: nodeId, data: { label: (meta as any)?.label as string } } as GraphNode))
  }, [awaitEdgeGroups, nodeMetaMap, selectedNode])

  const handleAddAwait = useCallback(() => {
    if (!selectedNode || !awaitCandidate) return
    addEdgeWithType({ source: awaitCandidate, target: selectedNode.id }, 'await')
    setAwaitCandidate('')
  }, [addEdgeWithType, awaitCandidate, selectedNode])

  const handleRemoveAwait = useCallback((edgeIds: string[]) => {
    edgeIds.forEach((edgeId) => removeEdge(edgeId))
  }, [removeEdge])

  // 섹션 토글
  const toggleSection = useCallback((section: keyof ExpandedSections) => {
    setExpandedSections((prev) => ({
      ...prev,
      [section]: !prev[section],
    }))
  }, [])

  const handleToggleBasic = useCallback(() => toggleSection('basic'), [toggleSection])
  const handleToggleConfig = useCallback(() => toggleSection('config'), [toggleSection])
  const handleToggleAwaiting = useCallback(() => toggleSection('awaiting'), [toggleSection])

  if (!propertiesPanelOpen) return null

  // 엣지가 Select된 경우
  if (selectedEdge) {
    return (
      <div
        className="flex flex-col h-full overflow-hidden"
      >
        <EdgePropertiesPanel />
      </div>
    )
  }

  return (
    <div
      className="flex flex-col h-full overflow-hidden"
    >
      {/* 헤더 */}
      <div className="panel-header">
        <div className="panel-title">
          <Settings size={16} className="text-ide-accent" />
          {t('properties.panel.title')}
        </div>
        <div className="flex items-center gap-1">
          {/* View Mode Toggle */}
          {selectedNode && (
            <div className="flex items-center rounded-md p-0.5">
              <button
                onClick={() => setViewMode('smart')}
                className={clsx(
                  'flex items-center gap-1 px-2 py-1 text-xs rounded transition-colors',
                  viewMode === 'smart'
                    ? 'bg-ide-accent text-white'
                    : 'text-ide-muted hover:text-ide-text'
                )}
                title={t('properties.panel.smartViewTitle')}
              >
                <Sparkles size={12} />
              </button>
              <button
                onClick={() => setViewMode('full')}
                className={clsx(
                  'flex items-center gap-1 px-2 py-1 text-xs rounded transition-colors',
                  viewMode === 'full'
                    ? 'bg-ide-accent text-white'
                    : 'text-ide-muted hover:text-ide-text'
                )}
                title={t('properties.panel.fullViewTitle')}
              >
                <List size={12} />
              </button>
            </div>
          )}
          <button onClick={togglePropertiesPanel} className="btn-icon-sm">
            <X size={14} />
          </button>
        </div>
      </div>

      {/* 컨텐츠 */}
      <div className="flex-1 overflow-y-auto scrollbar-thin">
        {selectedNode ? (
          <div className="p-3 space-y-4">
            {/* Smart View - AI-prioritized fields */}
            {viewMode === 'smart' && (
              <div className="animate-soft-leap-in-fast">
                <div className="flex items-center gap-2 mb-3 pb-2 border-b border-ide-border">
                  <Sparkles size={14} className="text-ide-accent" />
                  <span className="text-xs text-ide-muted">{t('properties.panel.smartFields')}</span>
                  <span className="text-2xs ml-auto">
                    {localData.nodeType || 'unknown'}
                  </span>
                </div>
                <GenerativeFieldRenderer
                  nodeType={localData.nodeType || 'unknown'}
                  nodeData={localData}
                  allFields={getFieldsForNodeType(localData.nodeType || 'unknown')}
                  maxVisibleFields={3}
                  onFieldChange={handleChange}
                  showPriorityIndicators
                />
              </div>
            )}

            {/* Full View - All sections */}
            {viewMode === 'full' && (
              <>
                {/* Basic Info */}
                <BasicSection
                  expanded={expandedSections.basic}
                  onToggle={handleToggleBasic}
                  localData={localData}
                  handleChange={handleChange}
                  handleBatchChange={handleBatchChange}
                  handleToggleEntry={handleToggleEntry}
                  selectedNode={selectedNode}
                  nodeSchema={nodeSchema as any}
                />

                {/* Tool Config */}
                <ToolConfigSection
                  expanded={expandedSections.config}
                  onToggle={handleToggleConfig}
                  localData={localData}
                  handleChange={handleChange}
                  handleNestedChange={handleNestedChange}
                  tools={tools}
                  manifest={manifest}
                  nodeSchema={nodeSchema as any}
                />

                {/* Processor Reference */}
                <ProcessorRefSection
                  expanded={expandedSections.config}
                  onToggle={handleToggleConfig}
                  localData={localData}
                  processors={processors}
                />

                {/* LLM Config */}
                <LLMConfigSection
                  nodeId={selectedNode.id}
                  expanded={expandedSections.config}
                  onToggle={handleToggleConfig}
                  localData={localData}
                  handleNestedChange={handleNestedChange}
                  handleReplaceLLMConfig={(nextConfig) => handleReplaceNestedObject('llm_config', nextConfig)}
                  providers={providers}
                  providersLoaded={providersLoaded}
                  providerSchema={providerSchema as any}
                  loadingSchema={loadingSchema}
                  nodeSchema={nodeSchema as any}
                  tools={tools}
                />
              </>
            )}

            {/* Await Dependencies */}
            <PropertySection
              title={t('properties.panel.awaiting')}
              expanded={expandedSections.awaiting}
              onToggle={handleToggleAwaiting}
            >
              <div className="space-y-2">
                <div className="flex items-center gap-2">
                  <select
                    value={awaitCandidate}
                    onChange={(e) => setAwaitCandidate(e.target.value)}
                    className="input flex-1 text-xs"
                  >
                    <option value="">{t('properties.panel.selectNodeToAwait')}</option>
                    {availableAwaitSources.map((node) => (
                      <option key={node.id} value={node.id}>
                        {node.data?.label || node.id}
                      </option>
                    ))}
                  </select>
                  <button
                    onClick={handleAddAwait}
                    className="btn-secondary !px-3"
                    disabled={!awaitCandidate}
                  >
                    {t('common.add')}
                  </button>
                </div>

                {awaitEdgeGroups.length > 0 ? (
                  <div className="space-y-1.5">
                    {awaitEdgeGroups.map((group) => (
                      <div
                        key={group.nodeId}
                        className="flex items-center justify-between px-2 py-1.5 rounded border border-ide-border bg-ide-panel"
                      >
                        <div className="flex items-center gap-2">
                          <span className="text-xs text-ide-text">{group.label}</span>
                          {group.edgeIds.length > 1 && (
                            <span className="text-[10px] text-ide-muted">
                              x{group.edgeIds.length}
                            </span>
                          )}
                        </div>
                        <button
                          onClick={() => handleRemoveAwait(group.edgeIds)}
                          className="btn-icon-sm"
                          title={t('properties.panel.removeAwaitDependency')}
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="text-xs text-ide-muted">{t('properties.panel.noAwaitDependencies')}</div>
                )}
              </div>
            </PropertySection>

            {/* Actions */}
            <div className="pt-4 border-t border-ide-border space-y-2">
              {/* Add Edge Button */}
              <button
                onClick={() => setShowEdgeCreator(true)}
                className="btn-secondary w-full"
              >
                <ArrowRight size={14} />
                {t('properties.panel.addEdge')}
              </button>

              {/* Delete Button */}
              <button onClick={handleDelete} className="btn-danger w-full">
                <Trash2 size={14} />
                {t('properties.panel.deleteNode')}
              </button>
            </div>

            {/* Edge Creator Panel Modal */}
            {showEdgeCreator && selectedNode && (
              <div className="fixed inset-0 z-modal flex items-center justify-center">
                {/* Backdrop */}
                <div
                  className="absolute inset-0 bg-black/60 backdrop-blur-sm"
                  onClick={() => setShowEdgeCreator(false)}
                />
                {/* Modal */}
                <EdgeCreatorPanel
                  sourceNode={selectedNode as any}
                  onClose={() => setShowEdgeCreator(false)}
                  className="relative w-80 max-h-[80vh] overflow-y-auto"
                />
              </div>
            )}
          </div>
        ) : (
          <div className="empty-state">
            <div className="empty-state-icon">
              <Settings size={28} className="" />
            </div>
            <p className="empty-state-description">{t('properties.panel.empty')}</p>
          </div>
        )}
      </div>

      {/* Node ID */}
      {selectedNode && (
        <div className="panel-footer">
          <div className="flex items-center justify-between text-xs text-ide-muted">
            <span className="font-mono">ID: {selectedNode.id}</span>
            <button
              onClick={() => navigator.clipboard.writeText(selectedNode.id)}
              className="btn-icon-sm !p-1"
              title={t('properties.panel.copyId')}
            >
              <Copy size={12} />
            </button>
          </div>
        </div>
      )}

      {/* Delete Confirm 모달 */}
      <ConfirmModal {...confirmModalProps} />
    </div>
  )
}

export default PropertiesPanel

