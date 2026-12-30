import { useState, useEffect, useMemo } from 'react'
import {
  X, Save, Play, Code, Settings, FileJson, AlertTriangle, CheckCircle,
  HelpCircle, Zap, Globe, Database, Cpu, MessageSquare, ArrowRight, Sparkles,
  Server, Terminal, Network, Activity, Download, Video, Monitor, Bot, Plug, Brain, Radio,
  Wand2, Clipboard, Loader2, Layout
} from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import apiClient from '../../api/client'
import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'
import ToolCodeEditor from './ToolCodeEditor'
import ToolTester from './ToolTester'
import { segmentRegistry } from '../chat/blocks/registry/index'
import { Modal } from '../ui/Modal'
import { getToolTemplateDisabledReason } from '../../features/feature-gates'

// 아이콘 문자열 → React 컴포넌트 매핑
const ICON_MAP = {
  globe: Globe,
  zap: Zap,
  database: Database,
  cpu: Cpu,
  server: Server,
  terminal: Terminal,
  network: Network,
  activity: Activity,
  download: Download,
  video: Video,
  monitor: Monitor,
  bot: Bot,
  plug: Plug,
  brain: Brain,
  radio: Radio,
  'message-square': MessageSquare,
}

// 도구 템플릿 정의
const TOOL_TEMPLATES = [
  {
    id: 'magic_paste',
    name: 'Magic Paste ✨',
    description: 'Auto-create from JSON, cURL, OpenAPI, or plain language',
    icon: Wand2,
    color: 'text-purple-400',
    isMagic: true,  // 특별 처리 플래그
    template: null
  },
  {
    id: 'http_api',
    name: 'REST API call',
    description: 'Tool for calling external REST APIs',
    icon: Globe,
    color: 'text-blue-400',
    template: {
      name: 'my_api_tool',
      display_name: 'My API Tool',
      description: 'Calls an external API and retrieves data',
      category: 'api',
      output_type: 'text',
      definition: {
        description: 'Calls an external API and retrieves data',
        tool_provider: {
          provider_type: 'http',
          url_template: 'https://api.example.com/v1/endpoint',
          http_method: 'POST',
          headers: { 'Authorization': 'Bearer ${env.API_KEY}', 'Content-Type': 'application/json' },
          body_template: { query: '${inputs.query}' }
        },
        input_schema: {
          type: 'object',
          properties: {
            query: { type: 'string', description: 'Search query' }
          },
          required: ['query']
        }
      }
    }
  },
  {
    id: 'webhook',
    name: 'Webhook Send',
    description: 'Send data to an external webhook endpoint',
    icon: Zap,
    color: 'text-yellow-400',
    template: {
      name: 'send_webhook',
      display_name: 'Send Webhook',
      description: 'Sends event payloads to an external webhook URL',
      category: 'utility',
      output_type: 'text',
      definition: {
        description: 'Sends event payloads to an external webhook URL',
        tool_provider: {
          provider_type: 'http',
          url_template: '${env.WEBHOOK_URL}',
          http_method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body_template: { event: '${inputs.event_name}', data: '${inputs.payload}' }
        },
        input_schema: {
          type: 'object',
          properties: {
            event_name: { type: 'string', description: 'Event name' },
            payload: { type: 'string', description: 'Payload data (JSON string)' }
          },
          required: ['event_name', 'payload']
        }
      }
    }
  },
  {
    id: 'data_fetch',
    name: 'Data Fetch',
    description: 'Fetch data with a GET request',
    icon: Database,
    color: 'text-green-400',
    template: {
      name: 'fetch_data',
      display_name: 'Fetch Data',
      description: 'Fetches data from an external API',
      category: 'data',
      output_type: 'text',
      definition: {
        description: 'Fetches data from an external API',
        tool_provider: {
          provider_type: 'http',
          url_template: 'https://api.example.com/data/{id}',
          http_method: 'GET',
          headers: { 'Authorization': 'Bearer ${env.API_KEY}' }
        },
        input_schema: {
          type: 'object',
          properties: {
            id: { type: 'string', description: 'Data ID to fetch' }
          },
          required: ['id']
        }
      }
    }
  },
  {
    id: 'empty',
    name: 'Empty Tool',
    description: 'Build from scratch manually',
    icon: Sparkles,
    color: 'text-purple-400',
    template: null
  }
]

const CUSTOM_CATEGORY_RECENT_KEY = 'kait_custom_tool_category_recent_order'

function normalizeCategoryToken(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
}

function toCustomCategoryId(categoryValue: unknown): string | null {
  const token = normalizeCategoryToken(categoryValue)
  if (!token || token === 'custom') return 'custom'
  if (token === 'mcp' || token.startsWith('mcp/') || token.startsWith('mcp_')) return null
  if (token.startsWith('custom/')) return token
  return `custom/${token}`
}

function buildCustomRecentCategoryIds(customCategoryId: string): string[] {
  const normalized = normalizeCategoryToken(customCategoryId)
  if (!normalized) return []
  if (normalized === 'custom') return ['custom']

  const ids: string[] = [normalized]
  let current = normalized
  while (current.includes('/') && current !== 'custom') {
    current = current.slice(0, current.lastIndexOf('/'))
    if (current && current.startsWith('custom/')) {
      ids.push(current)
    }
  }
  ids.push('custom')
  return Array.from(new Set(ids))
}

function persistCustomCategoryRecommendation(categoryValue: unknown): string | null {
  const customCategoryId = toCustomCategoryId(categoryValue)
  if (!customCategoryId) return null

  if (typeof window === 'undefined') return customCategoryId

  try {
    const raw = window.localStorage.getItem(CUSTOM_CATEGORY_RECENT_KEY)
    const parsed = raw ? JSON.parse(raw) : []
    const existing = Array.isArray(parsed)
      ? parsed
        .map((item) => normalizeCategoryToken(item))
        .filter((item): item is string => Boolean(item))
      : []
    const preferredIds = buildCustomRecentCategoryIds(customCategoryId)
    const nextOrder = [
      ...preferredIds,
      ...existing.filter((id) => !preferredIds.includes(id)),
    ].slice(0, 100)
    window.localStorage.setItem(CUSTOM_CATEGORY_RECENT_KEY, JSON.stringify(nextOrder))
  } catch (error) {
    console.warn('[ToolBuilder] Failed to persist custom category recommendation order:', error)
  }

  return customCategoryId
}

/**
 * UTCP Tool Builder Modal
 *
 * 사용자 정의 도구 Create/Edit
 */
interface StoreState {
  toolBuilderOpen: boolean
  editingToolId: string | null
  closeToolBuilder: () => void
}

function ToolBuilderModal({ onSave }: { onSave?: () => void }) {
  const { t } = useTranslation()
  const { toolBuilderOpen, editingToolId, closeToolBuilder } = useStore((state) => ({
    toolBuilderOpen: Boolean((state as any).toolBuilderOpen),
    editingToolId: ((state as any).editingToolId ?? null) as string | null,
    closeToolBuilder: (state as any).closeToolBuilder as () => void,
  }), shallow) as StoreState

  const [showTemplates, setShowTemplates] = useState(false)
  const [showMagicPaste, setShowMagicPaste] = useState(false)  // Magic Paste 모드
  const [activeTab, setActiveTab] = useState('basic')
  const [saving, setSaving] = useState(false)
  const [validating, setValidating] = useState(false)
  const [validation, setValidation] = useState<{ is_valid: boolean; errors?: string[]; warnings?: string[] } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [builderSessionKey, setBuilderSessionKey] = useState(0)

  // 메타데이터 (백엔드에서 동적 로드)
  const [metadata, setMetadata] = useState<any | null>(null)
  const [metadataLoading, setMetadataLoading] = useState(false)

  // Form state
  const [formData, setFormData] = useState({
    name: '',
    display_name: '',
    description: '',
    category: 'custom',
    output_type: 'text',
    tags: [] as string[],
    slot_config: {
      tool_call: { mode: 'default' },
      skeleton: { mode: 'default' },
      tool_output: { mode: 'default' },
    },
    definition: {
      description: '',
      tool_provider: {
        provider_type: 'http',
        url_template: '',
        http_method: 'POST',
        headers: {},
        body_template: {}
      },
      input_schema: {
        type: 'object',
        properties: {},
        required: []
      }
    }
  })

  // 메타데이터 로드 (최초 1회, 캐싱)
  useEffect(() => {
    if (!metadata && !metadataLoading) {
      setMetadataLoading(true)
      apiClient.getToolMetadata()
        .then(data => {
          setMetadata(data)
        })
        .catch(err => {
          console.error('Failed to load tool metadata:', err)
        })
        .finally(() => {
          setMetadataLoading(false)
        })
    }
  }, [metadata, metadataLoading])

  // Provider 타입 목록 (메타데이터에서 동적 로드, fallback 포함)
  const providerTypes = useMemo(() => {
    if (metadata?.provider_types) {
      return metadata.provider_types.map((p: any) => ({
        ...p,
        icon: (ICON_MAP as Record<string, any>)[p.icon] || Globe
      }))
    }
    // Fallback: 메타데이터 로드 전 또는 Failed 시
    return [
      { type: 'http', name: 'HTTP / REST API', icon: Globe, category: 'common' },
      { type: 'native', name: 'Native Python', icon: Cpu, category: 'common' },
      { type: 'websocket', name: 'WebSocket', icon: Zap, category: 'common' },
      { type: 'graphql', name: 'GraphQL', icon: Database, category: 'common' },
      { type: 'sse', name: 'Server-Sent Events', icon: Radio, category: 'common' },
    ]
  }, [metadata])

  const toolCallTemplates = useMemo(() => {
    return segmentRegistry.getAvailableTemplates('tool_call')
  }, [])

  // Load existing tool data or show template selection
  useEffect(() => {
    if (editingToolId && toolBuilderOpen) {
      loadTool(editingToolId)
      setShowTemplates(false)
      setShowMagicPaste(false)
      setBuilderSessionKey((prev) => prev + 1)
    } else if (toolBuilderOpen) {
      // 새 도구 Create 시 템플릿 Select 화면 먼저 표시
      setShowTemplates(true)
      setShowMagicPaste(false)
      resetForm()
      setBuilderSessionKey((prev) => prev + 1)
    }
  }, [editingToolId, toolBuilderOpen])

  const resetForm = () => {
    setFormData({
      name: '',
      display_name: '',
      description: '',
      category: 'custom',
      output_type: 'text',
      tags: [],
      slot_config: {
        tool_call: { mode: 'default' },
        skeleton: { mode: 'default' },
        tool_output: { mode: 'default' },
      },
      definition: {
        description: '',
        tool_provider: {
          provider_type: 'http',
          url_template: '',
          http_method: 'POST',
          headers: {},
          body_template: {}
        },
        input_schema: {
          type: 'object',
          properties: {},
          required: []
        }
      }
    })
    setValidation(null)
    setError(null)
    setActiveTab('basic')
  }

  const selectTemplate = (template: any) => {
    const disabledReason = getToolTemplateDisabledReason(template.id)
    if (disabledReason) {
      setError(disabledReason)
      return
    }

    // Magic Paste Select 시 특별 처리
    if (template.isMagic) {
      setShowTemplates(false)
      setShowMagicPaste(true)
      return
    }

    if (template.template) {
      setFormData({
        ...template.template,
        tags: [],
        slot_config: {
          tool_call: { mode: 'default' },
          skeleton: { mode: 'default' },
          tool_output: { mode: 'default' },
        },
      })
    } else {
      resetForm()
    }
    setShowTemplates(false)
    setShowMagicPaste(false)
  }

  /**
   * Magic Paste 결과를 폼 데이터로 변환
   * UTCP 매뉴얼 → UI 폼 데이터 매핑
   */
  const updateFromUtcpManual = (utcpManual: any) => {
    // UTCP inputs → input_schema 매핑
    const inputSchema = utcpManual.inputs || { type: 'object', properties: {}, required: [] }

    // Extract tags from top-level OR metadata
    const tags = utcpManual.tags || utcpManual.metadata?.tags || []

    setFormData(prev => {
      // Extract output_type if present in metadata
      const outputType = utcpManual.metadata?.output_type || utcpManual.output_type || prev.output_type

      return {
        ...prev,
        name: utcpManual.name || prev.name,
        display_name: utcpManual.display_name || utcpManual.name || prev.display_name,
        description: utcpManual.description || prev.description,
        category: utcpManual.category || prev.category,
        output_type: outputType,
        tags: tags,
        definition: {
          ...utcpManual, // Preserve ALL original fields (examples, usage_notes, outputs, etc.)
          description: utcpManual.description || prev.definition.description,
          tool_provider: utcpManual.tool_provider || prev.definition.tool_provider,
          input_schema: inputSchema
        }
      }
    })
  }

  /**
   * Magic Paste 결과를 폼 데이터로 변환
   * UTCP 매뉴얼 → UI 폼 데이터 매핑
   */
  const applyMagicPasteResult = (utcpManual: any) => {
    updateFromUtcpManual(utcpManual)
    setShowMagicPaste(false)
    setActiveTab('basic')  // Basic Info 탭으로 이동하여 Review
  }

  const loadTool = async (toolId: string) => {
    try {
      const tool = await apiClient.getUserTool(toolId) as any
      setFormData({
        name: tool.name,
        display_name: tool.display_name || '',
        description: tool.description || '',
        category: tool.category || 'custom',
        output_type: tool.output_type || 'text',
        tags: tool.tags || [],
        slot_config: tool.slot_config || {
          tool_call: { mode: 'default' },
          skeleton: { mode: 'default' },
          tool_output: { mode: 'default' },
        },
        definition: {
          ...tool.definition,
          input_schema: tool.definition.inputs || { type: 'object', properties: {}, required: [] }
        }
      })
    } catch (err) {
      setError('Failed to load tool: ' + (err as Error).message)
    }
  }

  const handleValidate = async () => {
    setValidating(true)
    try {
      const result = await apiClient.validateUserToolDefinition({
        ...formData.definition,
        name: formData.name
      })
      setValidation(result)
    } catch (err) {
      setValidation({ is_valid: false, errors: [(err as Error).message] })
    } finally {
      setValidating(false)
    }
  }

  const handleSave = async () => {
    setSaving(true)
    setError(null)
    try {
      // 1. Maintain Data Integrity: Start with existing definition to preserve extra fields (outputs, examples, etc.)
      // UI form state (formData) overrides specific fields, but shouldn't strip others.
      const baseDefinition = (formData.definition || {}) as any

      const definitionPayload = {
        ...baseDefinition,
        schema_version: '1.0',
        name: formData.name, // definition에도 name 필수
        description: formData.description || baseDefinition.description || '',

        // Sync Inputs: input_schema (UI) -> inputs (UTCP)
        inputs: formData.definition.input_schema || baseDefinition.inputs || { type: 'object', properties: {}, required: [] },

        // Ensure provider config is merged correctly
        tool_provider: {
          ...baseDefinition.tool_provider,
          // url → url_template 호환성 처리
          url_template: baseDefinition.tool_provider?.url_template || (baseDefinition.tool_provider as any)?.url
        },

        // UI Top-level fields
        output_type: formData.output_type,
        metadata: {
          ...(baseDefinition.metadata || {}),
          tags: formData.tags
        }
      }

      // 2. Remove internal UI fields if present (cleanup)
      if ((definitionPayload as any).input_schema) {
        delete (definitionPayload as any).input_schema
      }

      // Final API payload
      const apiPayload = {
        ...formData,
        definition: definitionPayload
      }

      const savedTool = editingToolId
        ? await apiClient.updateUserTool(editingToolId, apiPayload as any)
        : await apiClient.createUserTool(apiPayload as any)

      const savedCategory = savedTool?.category ?? apiPayload.category
      const normalizedSavedCategory = normalizeCategoryToken(savedCategory)
      const savedProviderType = normalizeCategoryToken(
        savedTool?.definition?.tool_provider?.provider_type
        || apiPayload?.definition?.tool_provider?.provider_type
      )
      const isMcpTool = (
        normalizedSavedCategory === 'mcp'
        || normalizedSavedCategory.startsWith('mcp/')
        || normalizedSavedCategory.startsWith('mcp_')
        || savedProviderType === 'mcp'
      )
      const customCategoryId = isMcpTool
        ? null
        : persistCustomCategoryRecommendation(savedCategory)

      // 3. Real-time Refresh: Immediately force reload tools and focus newest category
      const store = useStore.getState() as any
      await store.loadAllTools?.(true)
      store.setToolSearchQuery?.('')

      if (customCategoryId) {
        store.setToolSource?.('custom')
        store.setToolCategory?.(customCategoryId)
      } else {
        if (isMcpTool) {
          store.setToolSource?.('mcp')
          store.setToolCategory?.('mcp')
        }
      }
      if (savedTool?.name) {
        store.setFocusedTool?.(savedTool.name)
      }

      onSave?.()
    } catch (err: any) {
      const detail = err.response?.data?.detail
      if (Array.isArray(detail)) {
        // Pydantic validation errors
        setError(detail.map((e: any) => `${e.loc?.join('.')} - ${e.msg}`).join(', '))
      } else if (typeof detail === 'object' && detail !== null) {
        setError(JSON.stringify(detail))
      } else {
        setError(detail || err.message)
      }
    } finally {
      setSaving(false)
    }
  }

  const updateField = (path: string, value: any) => {
    setFormData(prev => {
      const updated = { ...prev } as any
      const parts = path.split('.')
      let current = updated
      for (let i = 0; i < parts.length - 1; i++) {
        current[parts[i]] = { ...current[parts[i]] }
        current = current[parts[i]]
      }
      current[parts[parts.length - 1]] = value
      return updated
    })
  }

  const updateSlotConfig = (slotKey: string, field: string, value: any) => {
    setFormData(prev => {
      const currentSlotConfig = prev.slot_config || {
        tool_call: { mode: 'default' },
        skeleton: { mode: 'default' },
        tool_output: { mode: 'default' },
      }

      return {
        ...prev,
        slot_config: {
          ...currentSlotConfig,
          [slotKey]: {
            ...((currentSlotConfig as any)[slotKey] || { mode: 'default' }),
            [field]: value,
          },
        },
      }
    })
  }

  if (!toolBuilderOpen) return null

  const tabs = [
    { id: 'basic', label: t('toolBuilder.tabs.basicInfo'), icon: Settings },
    { id: 'provider', label: t('toolBuilder.tabs.provider'), icon: Code },
    { id: 'schema', label: t('toolBuilder.tabs.inputSchema'), icon: FileJson },
    { id: 'json', label: t('toolBuilder.tabs.rawJson'), icon: FileJson },
    { id: 'test', label: t('toolBuilder.tabs.test'), icon: Play },
    { id: 'render', label: t('toolBuilder.tabs.render'), icon: Layout },
  ]

  return (
    <Modal
      open={true}
      onClose={closeToolBuilder}
      size="full"
      className="w-[900px] max-w-[95vw] h-[700px] max-h-[90vh] flex flex-col !p-0 bg-ide-sidebar border border-ide-border rounded-lg overflow-hidden"
    >
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-3 border-b border-ide-border flex-shrink-0">
        <h2 className="text-sm font-semibold text-ide-text">
          {editingToolId ? t('toolBuilder.header.editTool') : t('toolBuilder.header.createTool')}
        </h2>
        <div className="flex items-center gap-2">
          <button
            onClick={handleValidate}
            disabled={validating}
            className="btn-secondary text-xs"
          >
            {validating ? t('toolBuilder.buttons.validating') : t('toolBuilder.buttons.validate')}
          </button>
          <button
            onClick={handleSave}
            disabled={saving}
            className="btn-primary text-xs flex items-center gap-1"
          >
            <Save size={12} />
            {saving ? t('common.loading') : t('common.save')}
          </button>
          <button onClick={closeToolBuilder} className="btn-icon">
            <X size={16} />
          </button>
        </div>
      </div>

      {/* Validation/Error Messages */}
      {error && (
        <div className="mx-4 mt-3 error-box flex items-center gap-2 text-xs flex-shrink-0">
          <AlertTriangle size={14} />
          {error}
        </div>
      )}
      {validation && (
        <div className={clsx(
          'mx-4 mt-3 flex items-center gap-2 text-xs flex-shrink-0',
          validation.is_valid ? 'success-box' : 'warning-box'
        )}>
          {validation.is_valid ? <CheckCircle size={14} /> : <AlertTriangle size={14} />}
          {validation.is_valid ? t('toolBuilder.validation.validDefinition') : validation.errors?.join(', ')}
          {(validation.warnings?.length ?? 0) > 0 && (
            <span className="ml-2 opacity-80">
              {t('toolBuilder.validation.warnings')}: {validation.warnings?.join(', ')}
            </span>
          )}
        </div>
      )}

      {/* Tabs */}
      <div className="flex border-b border-ide-border flex-shrink-0">
        {tabs.map(tab => {
          const Icon = tab.icon
          return (
            <button
              key={tab.id}
              onClick={() => {
                if (showTemplates || showMagicPaste) {
                  setShowTemplates(false)
                  setShowMagicPaste(false)
                }
                setActiveTab(tab.id)
              }}
              className={clsx(
                'flex items-center gap-1.5 px-4 py-2 text-xs border-b-2 transition-colors',
                activeTab === tab.id
                  ? 'border-ide-accent text-ide-accent'
                  : 'border-transparent text-ide-muted hover:text-ide-text'
              )}
            >
              <Icon size={14} />
              {tab.label}
            </button>
          )
        })}
      </div>

      {/* Content */}
      <div className="flex-1 overflow-y-auto p-4 min-h-0">
        {showTemplates ? (
          <TemplateSelectionScreen
            templates={TOOL_TEMPLATES}
            onSelect={selectTemplate}
            onSkip={() => setShowTemplates(false)}
            onStartRawJson={() => {
              setShowTemplates(false)
              setActiveTab('json')
            }}
          />
        ) : showMagicPaste ? (
          <MagicPasteScreen
            onResult={applyMagicPasteResult}
            onCancel={() => {
              setShowMagicPaste(false)
              setShowTemplates(true)
            }}
          />
        ) : (
          <>
            {activeTab === 'basic' && (
              <BasicInfoTab
                key={builderSessionKey}
                formData={formData}
                updateField={updateField}
                isEditing={!!editingToolId}
                metadata={metadata}
              />
            )}
            {activeTab === 'provider' && (
              <ProviderTab formData={formData} updateField={updateField} providerTypes={providerTypes} />
            )}
            {activeTab === 'schema' && (
              <SchemaTab formData={formData} updateField={updateField} />
            )}
            {activeTab === 'test' && (
              <ToolTester
                definition={formData.definition as any}
                toolId={editingToolId ?? undefined}
                inputSchema={formData.definition.input_schema}
              />
            )}
            {activeTab === 'render' && (
              <RenderTab
                formData={formData}
                updateSlotConfig={updateSlotConfig}
                templates={toolCallTemplates}
              />
            )}
            {activeTab === 'json' && (
              <JsonTab formData={formData} onUpdate={updateFromUtcpManual} />
            )}
          </>
        )}
      </div>
    </Modal>
  )
}

/**
 * Template Selection Screen
 */
function TemplateSelectionScreen({ templates, onSelect, onSkip, onStartRawJson }: { templates: any[]; onSelect: (t: any) => void; onSkip: () => void; onStartRawJson: () => void }) {
  const { t } = useTranslation()
  return (
    <div className="h-full flex flex-col">
      {/* Header */}
      <div className="text-center mb-6">
        <h3 className="text-base font-semibold text-ide-text mb-2">
          {t('toolBuilder.templates.title')}</h3>
        <p className="text-xs text-ide-muted">
          {t('toolBuilder.templates.description')}</p>
      </div>

      {/* Template Grid */}
      <div className="grid grid-cols-2 gap-4 flex-1">
        {templates.map((template: any) => {
          const Icon = template.icon
          const disabledReason = getToolTemplateDisabledReason(template.id)
          const isEnabled = !disabledReason
          return (
            <button
              key={template.id}
              onClick={() => {
                if (!isEnabled) return
                onSelect(template)
              }}
              aria-disabled={!isEnabled}
              title={isEnabled ? template.description : disabledReason}
              className={`group flex flex-col items-start p-4 bg-ide-bg border border-ide-border rounded-lg transition-all text-left ${isEnabled ? 'hover:border-ide-accent hover:bg-ide-accent/5' : 'opacity-60 cursor-not-allowed border-ide-border/60'}`}
            >
              <div className={clsx(
                "w-10 h-10 rounded-lg flex items-center justify-center mb-3 transition-colors",
                isEnabled ? "bg-ide-sidebar" : "",
                template.color
              )}>
                <Icon size={20} />
              </div>
              <h4 className={`text-sm font-medium text-ide-text mb-1 ${isEnabled ? 'group-hover:text-ide-accent' : ''}`}>
                {template.name}
              </h4>
              <p className="text-xs text-ide-muted">
                {template.description}
              </p>
              {!isEnabled && (
                <div className="mt-3 px-2 py-1 rounded border border-amber-500/30 bg-amber-500/10 text-3xs text-amber-300">
                  {disabledReason}
                </div>
              )}
              {isEnabled && template.id !== 'empty' && (
                <div className="mt-3 flex items-center gap-1 text-3xs text-ide-muted">
                  <ArrowRight size={10} />
                  <span>{t('toolBuilder.templates.clickToStart')}</span>
                </div>
              )}
            </button>
          )
        })}
      </div>

      {/* Help Section */}
      <div className="mt-6 p-4 border border-ide-border rounded-lg">
        <div className="flex items-start gap-3">
          <HelpCircle size={16} className="text-ide-accent mt-0.5 flex-shrink-0" />
          <div className="text-xs text-ide-muted space-y-2">
            <p className="font-medium text-ide-text">{t('toolBuilder.templates.whatIsToolTitle')}</p>
            <p>
              {t('toolBuilder.templates.whatIsToolLine1')}</p>
            <p>
              <span className="text-ide-accent">{t('toolBuilder.templates.providerType')}</span>{' '}
              {t('toolBuilder.templates.whatIsToolLine2')}</p>
          </div>
        </div>
      </div>

      {/* Skip Link */}
      <div className="mt-4 flex items-center justify-center gap-4">
        <button
          onClick={onSkip}
          className="text-xs text-ide-muted hover:text-ide-text transition-colors"
        >
          {t('toolBuilder.templates.startWithoutTemplate')}</button>
        <button
          onClick={onStartRawJson}
          className="text-xs text-ide-accent transition-colors"
        >
          {t('toolBuilder.templates.startWithRawJson')}
        </button>
      </div>
    </div>
  )
}

/**
 * Magic Paste Screen - cURL/OpenAPI/자연어에서 자동 Create
 */
function MagicPasteScreen({ onResult, onCancel }: { onResult: (utcp: any) => void; onCancel: () => void }) {
  const { t } = useTranslation()
  const [source, setSource] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [detectedType, setDetectedType] = useState<string | null>(null)
  const [envKeys, setEnvKeys] = useState<string[]>([])

  // 소스 타입 자동 감지 (클라이언트 사이드 힌트)
  useEffect(() => {
    if (!source.trim()) {
      setDetectedType(null)
      return
    }

    const trimmed = source.trim().toLowerCase()
    if (trimmed.startsWith('curl ') || trimmed.includes('curl -')) {
        setDetectedType(t('toolBuilder.magicPaste.detected.curl'))
      } else if (trimmed.includes('"openapi"') || trimmed.includes('"swagger"')) {
        setDetectedType(t('toolBuilder.magicPaste.detected.openapi'))
      } else if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
        setDetectedType(t('toolBuilder.magicPaste.detected.json'))
      } else {
        setDetectedType(t('toolBuilder.magicPaste.detected.plain'))
      }
  }, [source, t])

  const handleGenerate = async () => {
    if (!source.trim()) return

    setLoading(true)
    setError(null)

    // 1. Try Client-side JSON Parsing first
    try {
      const trimmed = source.trim()
      if (trimmed.startsWith('{')) {
        const json = JSON.parse(trimmed)
        // Check if it looks like a UTCP tool definition (has inputs/input_schema or tool_provider)
        if (json.name && (json.inputs || json.input_schema || json.tool_provider || json.definition)) {
          // Handle wrapped definition case
          const toolDef = json.definition ? { ...json, ...json.definition } : json
          onResult(toolDef)
          setLoading(false)
          return
        }
      }
    } catch (e) {
      // Not valid JSON, proceed to backend
    }

    try {
      const result = await apiClient.generateToolFromSource(source)

      if (!result.success) {
        setError(result.errors?.join(', ') || t('toolBuilder.magicPaste.unknownError'))
        return
      }

      // 환경변수 키 표시
      if (result.detected_env_keys?.length > 0) {
        setEnvKeys(result.detected_env_keys)
      }

      // 결과 Apply
      onResult(result.utcp_manual)
    } catch (err) {
      setError((err as any).response?.data?.detail || (err as Error).message)
    } finally {
      setLoading(false)
    }
  }

  const handlePaste = async () => {
    try {
      const text = await navigator.clipboard.readText()
      setSource(text)
    } catch (err) {
      console.error('Failed to read clipboard:', err)
    }
  }

  return (
    <div className="h-full flex flex-col">
      {/* Header */}
      <div className="text-center mb-4">
        <div className="inline-flex items-center justify-center w-12 h-12 rounded-xl bg-purple-500/20 mb-3">
          <Wand2 size={24} className="text-purple-400" />
        </div>
        <h3 className="text-base font-semibold text-ide-text mb-1">
          Magic Paste ✨
        </h3>
        <p className="text-xs text-ide-muted">
          {t('toolBuilder.magicPaste.description')}</p>
      </div>

      {/* Paste Area */}
      <div className="flex-1 flex flex-col min-h-0">
        <div className="flex items-center justify-between mb-2">
          <label className="text-xs text-ide-muted flex items-center gap-2">
            {t('toolBuilder.magicPaste.pasteSource')}{detectedType && (
              <span className="px-2 py-0.5 bg-purple-500/20 text-purple-300 rounded text-3xs">
                {detectedType}
              </span>
            )}
          </label>
          <button
            onClick={handlePaste}
            className="btn-secondary text-xs flex items-center gap-1"
          >
            <Clipboard size={12} />
            {t('toolBuilder.magicPaste.paste')}</button>
        </div>

        <textarea
          value={source}
          onChange={(e) => setSource(e.target.value)}
	          placeholder={`${t('toolBuilder.magicPaste.examplePrefix')}
	curl -X POST https://api.openai.com/v1/chat/completions \\ -H "Authorization: Bearer $OPENAI_API_KEY" \\ -H "Content-Type: application/json" \\ -d '{"model": "gpt-4", "messages": [...]}' -d '{"model": "gpt-4", "messages": [...]}' or paste a JSON tool definition... or an OpenAPI JSON spec... or describe it in natural language:
	"${t('toolBuilder.magicPaste.exampleNatural')}"`}
          className="input-sm w-full flex-1 font-mono text-xs resize-none min-h-[200px]"
        />

        {/* Error Message */}
        {error && (
          <div className="mt-3 p-3 bg-red-500/10 border border-red-500/30 rounded-lg">
            <div className="flex items-start gap-2">
              <AlertTriangle size={14} className="text-red-400 mt-0.5 flex-shrink-0" />
              <p className="text-xs text-red-300">{error}</p>
            </div>
          </div>
        )}

        {/* Detected Environment Keys */}
        {envKeys.length > 0 && (
          <div className="mt-3 p-3 bg-yellow-500/10 border border-yellow-500/30 rounded-lg">
            <p className="text-xs text-yellow-300 mb-2">
              {t('toolBuilder.magicPaste.detectedEnvKeys')}</p>
            <div className="flex flex-wrap gap-2">
              {envKeys.map((key) => (
                <code key={key} className="px-2 py-0.5 bg-yellow-500/20 text-yellow-300 rounded text-3xs">
                  ${'{'}env.{key}{'}'}
                </code>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Example Formats */}
      <div className="mt-4 grid grid-cols-3 gap-3">
        <div className="p-3 border border-ide-border rounded-lg">
          <div className="flex items-center gap-2 mb-1">
            <Terminal size={12} className="text-green-400" />
            <span className="text-xs text-ide-text">cURL</span>
          </div>
          <p className="text-3xs text-ide-muted">
            curl -X POST... command format</p>
        </div>
        <div className="p-3 border border-ide-border rounded-lg">
          <div className="flex items-center gap-2 mb-1">
            <FileJson size={12} className="text-blue-400" />
            <span className="text-xs text-ide-text">OpenAPI</span>
          </div>
          <p className="text-3xs text-ide-muted">
            Swagger/OpenAPI JSON spec</p>
        </div>
        <div className="p-3 border border-ide-border rounded-lg">
          <div className="flex items-center gap-2 mb-1">
            <MessageSquare size={12} className="text-purple-400" />
            <span className="text-xs text-ide-text">{t('toolBuilder.magicPaste.plainLanguage')}</span>
          </div>
          <p className="text-3xs text-ide-muted">
            LLM analyzes and creates a tool</p>
        </div>
      </div>

      {/* Actions */}
      <div className="mt-4 flex items-center justify-between">
        <button
          onClick={onCancel}
          className="text-xs text-ide-muted hover:text-ide-text transition-colors"
        >
          {t('toolBuilder.magicPaste.backToTemplates')}</button>

        <button
          onClick={handleGenerate}
          disabled={!source.trim() || loading}
          className="btn-primary text-xs flex items-center gap-2"
        >
          {loading ? (
            <>
              <Loader2 size={14} className="animate-spin" />
              {t('toolBuilder.magicPaste.creating')}
            </>
          ) : (
            <>
              <Wand2 size={14} />
              {t('toolBuilder.magicPaste.createTool')}</>
          )}
        </button>
      </div>
    </div>
  )
}

/**
 * Basic Info Tab - 메타데이터에서 동적으로 카테고리/출력타입 로드
 */
function BasicInfoTab({ formData, updateField, isEditing, metadata }: { formData: any; updateField: (path: string, value: any) => void; isEditing: boolean; metadata: any }) {
  const { t } = useTranslation()
  const [forceCustomCategoryMode, setForceCustomCategoryMode] = useState(false)
  const [customCategoryDraft, setCustomCategoryDraft] = useState('')
  // 메타데이터에서 동적 로드 (fallback 포함)
  const categories = useMemo(() => {
    const fallbackCategories = [
      { type: 'custom', name: 'Custom' },
      { type: 'api', name: 'API' },
      { type: 'data', name: 'Data' },
      { type: 'utility', name: 'Utility' },
      { type: 'ai', name: 'AI' },
    ]
    const sourceCategories = Array.isArray(metadata?.tool_categories)
      ? metadata.tool_categories
      : fallbackCategories

    const dedup = new Map<string, { type: string; name: string }>()
    for (const item of sourceCategories) {
      const type = String(item?.type || '').trim()
      if (!type) continue
      if (dedup.has(type)) continue
      dedup.set(type, {
        type,
        name: String(item?.name || type),
      })
    }
    return dedup.size > 0 ? Array.from(dedup.values()) : fallbackCategories
  }, [metadata])

  const categoryTypeSet = useMemo(
    () => new Set(categories.map((cat) => String(cat.type || '').trim()).filter(Boolean)),
    [categories],
  )

  const currentCategory = String(formData.category || '').trim()
  const isKnownCategory = currentCategory !== '' && categoryTypeSet.has(currentCategory)
  const showCustomCategoryInput = forceCustomCategoryMode || !isKnownCategory

  useEffect(() => {
    if (!isKnownCategory) {
      setCustomCategoryDraft(currentCategory)
      return
    }
    if (!forceCustomCategoryMode) {
      setCustomCategoryDraft('')
    }
  }, [currentCategory, isKnownCategory, forceCustomCategoryMode])

  const outputTypes = useMemo(() => {
    if (metadata?.output_types) {
      return metadata.output_types
    }
    return [
      { type: 'text', name: 'Text (text/JSON)' },
      { type: 'image', name: 'Image' },
      { type: 'video', name: 'Video' },
      { type: 'audio', name: 'Audio' },
    ]
  }, [metadata])

  // 현재 Select된 output type Info
  const selectedOutputType = useMemo(() => {
    return outputTypes.find((o: any) => o.type === formData.output_type)
  }, [outputTypes, formData.output_type])

  return (
    <div className="space-y-4 max-w-xl">
      {/* Tool Name */}
      <div>
        <label className="flex items-center gap-1 text-xs text-ide-muted mb-1">
          {t('toolBuilder.basic.toolName')} *
          <span className="group relative cursor-help">
            <HelpCircle size={12} className="" />
            <span className="absolute left-0 bottom-full mb-1 hidden group-hover:block w-64 p-2 text-3xs bg-ide-bg border border-ide-border rounded z-10">
              {t('toolBuilder.basic.toolNameHelp')}</span>
          </span>
        </label>
        <input
          type="text"
          value={formData.name}
          onChange={e => updateField('name', e.target.value)}
          disabled={isEditing}
          placeholder="my_custom_tool"
          className="input-sm w-full"
        />
        <p className="text-3xs text-ide-muted mt-1">
          {t('toolBuilder.basic.toolNameExample')}:<code className="text-ide-accent">search_web</code>, <code className="text-ide-accent">send_email</code>, <code className="text-ide-accent">get_weather</code>
        </p>
      </div>

      {/* Display Name */}
      <div>
        <label className="block text-xs text-ide-muted mb-1">{t('toolBuilder.basic.displayName')}</label>
        <input
          type="text"
          value={formData.display_name}
          onChange={e => updateField('display_name', e.target.value)}
          placeholder="My Custom Tool"
          className="input-sm w-full"
        />
        <p className="text-3xs text-ide-muted mt-1">
          {t('toolBuilder.basic.displayNameHelp')}</p>
      </div>

      {/* Description */}
      <div>
        <label className="flex items-center gap-1 text-xs text-ide-muted mb-1">
          {t('toolBuilder.basic.description')} *
          <span className="group relative cursor-help">
            <HelpCircle size={12} className="" />
            <span className="absolute left-0 bottom-full mb-1 hidden group-hover:block w-72 p-2 text-3xs bg-ide-bg border border-ide-border rounded z-10">
              <strong className="text-ide-text">{t('toolBuilder.basic.descriptionHelpLine1')}</strong>{' '}
              {t('toolBuilder.basic.descriptionHelpLine2')}</span>
          </span>
        </label>
        <textarea
          value={formData.description}
          onChange={e => {
            updateField('description', e.target.value)
            updateField('definition.description', e.target.value)
          }}
          placeholder="Describe what this tool does in detail..."
          rows={3}
          className="input-sm w-full resize-none"
        />
        <p className="text-3xs text-ide-muted mt-1">
          {t('toolBuilder.basic.descriptionHint')}</p>
      </div>

      {/* Category & Output Type */}
      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="block text-xs text-ide-muted mb-1">{t('toolBuilder.basic.category')}</label>
          <select
            value={showCustomCategoryInput ? '__custom__' : formData.category}
            onChange={(e) => {
              const nextValue = e.target.value
              if (nextValue === '__custom__') {
                setForceCustomCategoryMode(true)
                return
              }
              setForceCustomCategoryMode(false)
              setCustomCategoryDraft('')
              updateField('category', nextValue)
            }}
            className="input-sm w-full"
          >
            {categories.map(cat => (
              <option key={cat.type} value={cat.type}>{cat.name}</option>
            ))}
            <option value="__custom__">{t('toolBuilder.basic.categoryCustomOption')}</option>
          </select>
          {showCustomCategoryInput && (
            <div className="mt-2 space-y-1">
              <input
                type="text"
                value={customCategoryDraft}
                onChange={(e) => {
                  const nextCategory = e.target.value
                  setCustomCategoryDraft(nextCategory)
                  updateField('category', nextCategory)
                }}
                placeholder={t('toolBuilder.basic.categoryCustomPlaceholder')}
                className="input-sm w-full"
              />
              <p className="text-3xs text-ide-muted">{t('toolBuilder.basic.categoryCustomHelp')}</p>
            </div>
          )}
        </div>

        <div>
          <label className="flex items-center gap-1 text-xs text-ide-muted mb-1">
            {t('toolBuilder.basic.outputType')}
            <span className="group relative cursor-help">
            <HelpCircle size={12} className="" />
            <span className="absolute left-0 bottom-full mb-1 hidden group-hover:block w-64 p-2 text-3xs bg-ide-bg border border-ide-border rounded z-10">
                <strong className="text-ide-text">{t('toolBuilder.basic.outputTypeHelpLine1')}</strong>
                <br />
                <span className="text-ide-accent">{t('toolBuilder.basic.outputTypeMediaPrefix')}</span>{t('toolBuilder.basic.outputTypeHelpLine2')}</span>
            </span>
          </label>
          <select
            value={formData.output_type}
            onChange={e => updateField('output_type', e.target.value)}
            className="input-sm w-full"
          >
            {outputTypes.map((ot: any) => (
              <option key={ot.type} value={ot.type}>{ot.name}</option>
            ))}
          </select>
        </div>
      </div>

      {/* Output Type 설명 */}
      {selectedOutputType?.skeleton && (
        <div className="p-3 border rounded-lg">
          <div className="flex items-start gap-2">
            <Sparkles size={14} className="text-ide-accent mt-0.5 flex-shrink-0" />
            <div className="text-xs text-ide-muted">
              <p className="text-ide-text font-medium mb-1">{t('toolBuilder.basic.mediaGenerationTool')}</p>
              <p>{selectedOutputType.description}</p>
            </div>
          </div>
        </div>
      )}

      {/* Tags */}
      <div>
        <label className="block text-xs text-ide-muted mb-1">{t('toolBuilder.basic.tags')}</label>
        <input
          type="text"
          value={formData.tags.join(', ')}
          onChange={e => updateField('tags', e.target.value.split(',').map(t => t.trim()).filter(Boolean))}
          placeholder="tag1, tag2, tag3"
          className="input-sm w-full"
        />
        <p className="text-3xs text-ide-muted mt-1">
          {t('toolBuilder.basic.tagsHelp')}</p>
      </div>
    </div>
  )
}

/**
 * Provider Tab - 동적 Provider 목록
 * providerTypes는 백엔드 /user/tools/metadata API에서 로드됨
 */
function ProviderTab({ formData, updateField, providerTypes }: { formData: any; updateField: any; providerTypes: any }) {
  const { t } = useTranslation()
  const provider = formData.definition.tool_provider
  const providerType = provider.provider_type

  // 현재 Select된 provider의 Info 찾기
  const providerInfo = useMemo(() => {
    return providerTypes.find((p: any) => p.type === providerType)
  }, [providerTypes, providerType])

  // 카테고리별 그룹화
  const groupedProviders = useMemo(() => {
    const common = providerTypes.filter((p: any) => p.category === 'common')
    const advanced = providerTypes.filter((p: any) => p.category === 'advanced')
    return { common, advanced }
  }, [providerTypes])

  return (
    <div className="space-y-4">
      <div className="max-w-xl">
        <label className="block text-xs text-ide-muted mb-1">{t('toolBuilder.provider.providerType')} *</label>
        <select
          value={providerType}
          onChange={e => updateField('definition.tool_provider.provider_type', e.target.value)}
          className="input-sm w-full"
        >
          {groupedProviders.common.length > 0 && (
            <optgroup label={t('toolBuilder.provider.common')}>
              {groupedProviders.common.map((p: any) => (
                <option key={p.type} value={p.type}>{p.name}</option>
              ))}
            </optgroup>
          )}
          {groupedProviders.advanced.length > 0 && (
            <optgroup label={t('toolBuilder.provider.advanced')}>
              {groupedProviders.advanced.map((p: any) => (
                <option key={p.type} value={p.type}>{p.name}</option>
              ))}
            </optgroup>
          )}
        </select>

        {/* Provider type Description */}
        {providerInfo && (
          <div className="mt-3 p-3 border border-ide-border rounded-lg">
            <div className="flex items-start gap-3">
              <div className="w-8 h-8 rounded flex items-center justify-center flex-shrink-0">
                {providerInfo.icon && <providerInfo.icon size={16} className="text-ide-accent" />}
              </div>
              <div className="text-xs">
                <p className="text-ide-text mb-1">{providerInfo.description}</p>
                {providerInfo.examples && (
                  <p className="text-ide-muted">
                    <span className="text-ide-accent">{t('toolBuilder.provider.example')}:</span> {providerInfo.examples.join(', ')}
                  </p>
                )}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Provider별 Config UI */}
      {providerType === 'http' && (
        <HttpProviderConfig provider={provider} updateField={updateField} />
      )}

      {providerType === 'native' && (
        <NativeProviderConfig provider={provider} updateField={updateField} />
      )}

      {providerType === 'websocket' && (
        <WebSocketProviderConfig provider={provider} updateField={updateField} />
      )}

      {providerType === 'graphql' && (
        <GraphQLProviderConfig provider={provider} updateField={updateField} />
      )}

      {providerType === 'sse' && (
        <SSEProviderConfig provider={provider} updateField={updateField} />
      )}

      {providerType === 'grpc' && (
        <GRPCProviderConfig provider={provider} updateField={updateField} />
      )}

      {providerType === 'cli' && (
        <CLIProviderConfig provider={provider} updateField={updateField} />
      )}
    </div>
  )
}

function HttpProviderConfig({ provider, updateField }: { provider: any; updateField: any }) {
  const [headersJson, setHeadersJson] = useState(JSON.stringify(provider.headers || {}, null, 2))
  const [bodyJson, setBodyJson] = useState(JSON.stringify(provider.body_template || {}, null, 2))

  return (
    <div className="space-y-4">
      {/* Method & URL */}
      <div className="grid grid-cols-4 gap-4">
        <div className="col-span-1">
          <label className="block text-xs text-ide-muted mb-1">Method</label>
          <select
            value={provider.http_method || 'POST'}
            onChange={e => updateField('definition.tool_provider.http_method', e.target.value)}
            className="input-sm w-full"
          >
            <option value="GET">GET</option>
            <option value="POST">POST</option>
            <option value="PUT">PUT</option>
            <option value="DELETE">DELETE</option>
            <option value="PATCH">PATCH</option>
          </select>
        </div>
        <div className="col-span-3">
          <label className="flex items-center gap-1 text-xs text-ide-muted mb-1">
            URL Template *
            <span className="group relative cursor-help">
              <HelpCircle size={12} className="" />
              <span className="absolute left-0 bottom-full mb-1 hidden group-hover:block w-64 p-2 text-3xs bg-ide-bg border border-ide-border rounded z-10">
                URL path params use <code className="text-ide-accent">{'{'}user_id{'}'}</code>. Example:<code className="text-ide-accent">https://api.example.com/users/{'{'}user_id{'}'}</code>
              </span>
            </span>
          </label>
          <input
            type="text"
            value={provider.url_template || ''}
            onChange={e => updateField('definition.tool_provider.url_template', e.target.value)}
            placeholder="https://api.example.com/v1/endpoint"
            className="input-sm w-full font-mono text-xs"
          />
        </div>
      </div>

      {/* Headers */}
      <div>
        <label className="flex items-center gap-1 text-xs text-ide-muted mb-1">
          Headers (JSON)
          <span className="group relative cursor-help">
              <HelpCircle size={12} className="" />
              <span className="absolute left-0 bottom-full mb-1 hidden group-hover:block w-72 p-2 text-3xs bg-ide-bg border border-ide-border rounded z-10">
              For secret values like API keys, use <code className="text-ide-accent">${'{'}env.API_KEY{'}'}</code> format to reference environment variables. Configure them in settings.</span>
          </span>
        </label>
        <textarea
          value={headersJson}
          onChange={e => {
            setHeadersJson(e.target.value)
            try {
              updateField('definition.tool_provider.headers', JSON.parse(e.target.value))
            } catch {
              // ignore
            }
          }}
          placeholder='{"Authorization": "Bearer ${env.API_KEY}", "Content-Type": "application/json"}'
          rows={4}
          className="input-sm w-full font-mono text-xs resize-none"
        />
        <p className="text-3xs text-ide-muted mt-1">
          💡 Do not hardcode secrets. Use <code className="text-ide-accent">${'{'}env.ENV_VAR_NAME{'}'}</code> instead</p>
      </div>

      {/* Body Template */}
      <div>
        <label className="flex items-center gap-1 text-xs text-ide-muted mb-1">
          Body Template (JSON)
          <span className="group relative cursor-help">
              <HelpCircle size={12} className="" />
              <span className="absolute left-0 bottom-full mb-1 hidden group-hover:block w-72 p-2 text-3xs bg-ide-bg border border-ide-border rounded z-10">
              POST/PUT request body. Use <code className="text-ide-accent">${'{'}inputs.param_name{'}'}</code>, <code className="text-ide-accent">${'{'}env.API_KEY{'}'}</code>, <code className="text-ide-accent">${'{'}attachments.images[0].url{'}'}</code>.</span>
          </span>
        </label>
        <textarea
          value={bodyJson}
          onChange={e => {
            setBodyJson(e.target.value)
            try {
              updateField('definition.tool_provider.body_template', JSON.parse(e.target.value))
            } catch {
              // ignore
            }
          }}
          placeholder='{"query": "${inputs.query}", "limit": 10}'
          rows={6}
          className="input-sm w-full font-mono text-xs resize-none"
        />
        <p className="text-3xs text-ide-muted mt-1">
          💡 Use input-schema parameter names like <code className="text-ide-accent">${'{'}inputs.param_name{'}'}</code></p>
      </div>

      {/* Response Path */}
      <div>
        <label className="flex items-center gap-1 text-xs text-ide-muted mb-1">
          Response Path (optional)
          <span className="group relative cursor-help">
            <HelpCircle size={12} className="" />
            <span className="absolute left-0 bottom-full mb-1 hidden group-hover:block w-64 p-2 text-3xs bg-ide-bg border border-ide-border rounded z-10">
              Use this when you want to extract a specific field from API response. Example:<code className="text-ide-accent">data.items[0].name</code>
            </span>
          </span>
        </label>
        <input
          type="text"
          value={provider.response_path || ''}
          onChange={e => updateField('definition.tool_provider.response_path', e.target.value)}
          placeholder="data.result"
          className="input-sm w-full font-mono text-xs"
        />
        <p className="text-3xs text-ide-muted mt-1">
          Example:<code className="text-ide-accent">data.result</code>, <code className="text-ide-accent">items[0]</code>
        </p>
      </div>
    </div>
  )
}

function NativeProviderConfig({ provider, updateField }: { provider: any; updateField: any }) {
  return (
    <div className="space-y-4">
      <div>
        <label className="block text-xs text-ide-muted mb-1">Python Code</label>
        <ToolCodeEditor
          code={provider.implementation?.code || ''}
          onChange={code => updateField('definition.tool_provider.implementation', { type: 'python', code })}
        />
      </div>
    </div>
  )
}

function WebSocketProviderConfig({ provider, updateField }: { provider: any; updateField: any }) {
  return (
    <div className="space-y-4 max-w-xl">
      <div>
        <label className="block text-xs text-ide-muted mb-1">WebSocket URL *</label>
        <input
          type="text"
          value={provider.url || ''}
          onChange={e => updateField('definition.tool_provider.url', e.target.value)}
          placeholder="wss://api.example.com/ws"
          className="input-sm w-full font-mono text-xs"
        />
      </div>
    </div>
  )
}

function GraphQLProviderConfig({ provider, updateField }: { provider: any; updateField: any }) {
  const [variablesJson, setVariablesJson] = useState(JSON.stringify(provider.variables || {}, null, 2))

  return (
    <div className="space-y-4 max-w-xl">
      <div>
        <label className="block text-xs text-ide-muted mb-1">GraphQL Endpoint *</label>
        <input
          type="text"
          value={provider.url || ''}
          onChange={e => updateField('definition.tool_provider.url', e.target.value)}
          placeholder="https://api.example.com/graphql"
          className="input-sm w-full font-mono text-xs"
        />
      </div>
      <div>
        <label className="block text-xs text-ide-muted mb-1">GraphQL Query *</label>
        <textarea
          value={provider.query || ''}
          onChange={e => updateField('definition.tool_provider.query', e.target.value)}
          placeholder="query GetUser($id: ID!) { user(id: $id) { name email } }"
          rows={6}
          className="input-sm w-full font-mono text-xs resize-none"
        />
      </div>
      <div>
        <label className="block text-xs text-ide-muted mb-1">Variables Template (JSON)</label>
        <textarea
          value={variablesJson}
          onChange={e => {
            setVariablesJson(e.target.value)
            try {
              updateField('definition.tool_provider.variables', JSON.parse(e.target.value))
            } catch {
              // ignore
            }
          }}
          placeholder='{"id": "${user_id}"}'
          rows={4}
          className="input-sm w-full font-mono text-xs resize-none"
        />
      </div>
    </div>
  )
}

function SSEProviderConfig({ provider, updateField }: { provider: any; updateField: any }) {
  return (
    <div className="space-y-4 max-w-xl">
      <div>
        <label className="block text-xs text-ide-muted mb-1">SSE Endpoint URL *</label>
        <input
          type="text"
          value={provider.url || ''}
          onChange={e => updateField('definition.tool_provider.url', e.target.value)}
          placeholder="https://api.example.com/events"
          className="input-sm w-full font-mono text-xs"
        />
      </div>
    </div>
  )
}

function GRPCProviderConfig({ provider, updateField }: { provider: any; updateField: any }) {
  return (
    <div className="space-y-4 max-w-xl">
      <div>
        <label className="block text-xs text-ide-muted mb-1">gRPC Host *</label>
        <input
          type="text"
          value={provider.host || ''}
          onChange={e => updateField('definition.tool_provider.host', e.target.value)}
          placeholder="localhost:50051"
          className="input-sm w-full font-mono text-xs"
        />
      </div>
      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className="block text-xs text-ide-muted mb-1">Service Name *</label>
          <input
            type="text"
            value={provider.service || ''}
            onChange={e => updateField('definition.tool_provider.service', e.target.value)}
            placeholder="myservice.MyService"
            className="input-sm w-full font-mono text-xs"
          />
        </div>
        <div>
          <label className="block text-xs text-ide-muted mb-1">Method Name *</label>
          <input
            type="text"
            value={provider.method || ''}
            onChange={e => updateField('definition.tool_provider.method', e.target.value)}
            placeholder="GetData"
            className="input-sm w-full font-mono text-xs"
          />
        </div>
      </div>
    </div>
  )
}

function CLIProviderConfig({ provider, updateField }: { provider: any; updateField: any }) {
  return (
    <div className="space-y-4 max-w-xl">
      <div>
        <label className="block text-xs text-ide-muted mb-1">Command *</label>
        <input
          type="text"
          value={provider.command || ''}
          onChange={e => updateField('definition.tool_provider.command', e.target.value)}
          placeholder="python script.py"
          className="input-sm w-full font-mono text-xs"
        />
      </div>
      <div>
        <label className="block text-xs text-ide-muted mb-1">Arguments (JSON Array)</label>
        <input
          type="text"
          value={JSON.stringify(provider.args || [])}
          onChange={e => {
            try {
              updateField('definition.tool_provider.args', JSON.parse(e.target.value))
            } catch {
              // ignore
            }
          }}
          placeholder='["${input}", "--flag"]'
          className="input-sm w-full font-mono text-xs"
        />
      </div>
      <div>
        <label className="block text-xs text-ide-muted mb-1">Timeout (seconds)</label>
        <input
          type="number"
          value={provider.timeout || 30}
          onChange={e => updateField('definition.tool_provider.timeout', parseInt(e.target.value))}
          className="input-sm w-32"
        />
      </div>
    </div>
  )
}

/**
 * Schema Tab
 */
function SchemaTab({ formData, updateField }: { formData: any; updateField: any }) {
  const { t } = useTranslation()
  const [schemaJson, setSchemaJson] = useState(
    JSON.stringify(formData.definition.input_schema || { type: 'object', properties: {} }, null, 2)
  )
  const [parseError, setParseError] = useState<string | null>(null)

  const handleSchemaChange = (value: string) => {
    setSchemaJson(value)
    try {
      const parsed = JSON.parse(value)
      updateField('definition.input_schema', parsed)
      setParseError(null)
    } catch (e) {
      setParseError((e as Error).message)
    }
  }

  return (
    <div className="space-y-4">
      {/* Help Banner */}
      <div className="p-3 border rounded-lg">
        <div className="flex items-start gap-2">
          <HelpCircle size={14} className="text-ide-accent mt-0.5 flex-shrink-0" />
          <div className="text-xs text-ide-muted">
            <p className="text-ide-text font-medium mb-1">{t('toolBuilder.schema.whatIsInputSchemaTitle')}</p>
            <p>
              {t('toolBuilder.schema.whatIsInputSchemaDescription')}</p>
          </div>
        </div>
      </div>

      {/* Schema Editor */}
      <div>
        <label className="flex items-center gap-2 text-xs text-ide-muted mb-1">
          {t('toolBuilder.schema.inputSchema')}
          {parseError && <span className="status-text-error">⚠️ {t('toolBuilder.schema.invalidJson')}: {parseError}</span>}
          {!parseError && schemaJson.trim() && <span className="text-green-400">✓ {t('toolBuilder.schema.valid')}</span>}
        </label>
        <textarea
          value={schemaJson}
          onChange={e => handleSchemaChange(e.target.value)}
          rows={16}
          className="input-sm w-full font-mono text-xs resize-none"
        />
      </div>

      {/* Quick Reference */}
      <div className="grid grid-cols-2 gap-4">
        <div className="p-3 border border-ide-border rounded-lg">
          <p className="text-xs text-ide-text font-medium mb-2">📝 {t('toolBuilder.schema.defaultExample')}</p>
          <pre className="text-3xs text-ide-muted overflow-x-auto">
            {`{ "type": "object", "properties": { "query": { "type": "string", "description": "Search query" }, "limit": { "type": "integer", "default": 10, "description": "Result count" } }, "required": ["query"]
}`}
          </pre>
        </div>

        <div className="space-y-3">
          <div className="p-3 border border-ide-border rounded-lg">
            <p className="text-xs text-ide-text font-medium mb-2">🔤 {t('toolBuilder.schema.supportedTypes')}</p>
            <div className="text-3xs text-ide-muted space-y-1">
              <p><code className="text-ide-accent">string</code> - text</p>
              <p><code className="text-ide-accent">integer</code> - integer</p>
              <p><code className="text-ide-accent">number</code> - number</p>
              <p><code className="text-ide-accent">boolean</code> - true/false</p>
              <p><code className="text-ide-accent">array</code> - array</p>
              <p><code className="text-ide-accent">object</code> - object</p>
            </div>
          </div>

          <div className="p-3 border border-ide-border rounded-lg">
            <p className="text-xs text-ide-text font-medium mb-2">💡 {t('toolBuilder.schema.tips')}</p>
            <div className="text-3xs text-ide-muted space-y-1">
              <p>• <code className="text-ide-accent">description</code> {t('toolBuilder.schema.tipDescription')}</p>
              <p>• <code className="text-ide-accent">required</code> {t('toolBuilder.schema.tipRequired')}</p>
              <p>• <code className="text-ide-accent">default</code> {t('toolBuilder.schema.tipDefault')}</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

/**
 * Render Tab - 도구 슬롯(콜/스켈레톤/결과) 렌더링 Settings
 */
function RenderTab({ formData, updateSlotConfig, templates }: { formData: any; updateSlotConfig: any; templates: any }) {
  const { t } = useTranslation()
  const slots = [
    { key: 'tool_call', label: t('toolBuilder.render.slotToolCall'), description: t('toolBuilder.render.slotToolCallDesc') },
    { key: 'skeleton', label: t('toolBuilder.render.slotSkeleton'), description: t('toolBuilder.render.slotSkeletonDesc') },
    { key: 'tool_output', label: t('toolBuilder.render.slotToolOutput'), description: t('toolBuilder.render.slotToolOutputDesc') },
  ]

  return (
    <div className="space-y-4 max-w-xl">
      <div className="text-xs text-ide-muted">
        {t('toolBuilder.render.selectPerSlot')} <code className="text-ide-accent">tool_call</code> {t('toolBuilder.render.templateListSuffix')}</div>

      {slots.map((slot) => {
        const slotConfig = formData.slot_config?.[slot.key] || { mode: 'default' }
        return (
          <div key={slot.key} className="border border-ide-border rounded-lg p-3">
            <div className="flex items-center justify-between mb-2">
              <div>
                <div className="text-sm text-ide-text font-medium">{slot.label}</div>
                <div className="text-3xs text-ide-muted">{slot.description}</div>
              </div>
              <select
                value={slotConfig.mode || 'default'}
                onChange={(e) => updateSlotConfig(slot.key, 'mode', e.target.value)}
                className="input-sm"
              >
                <option value="default">{t('toolBuilder.render.modeDefault')}</option>
                <option value="template">{t('toolBuilder.render.modeTemplate')}</option>
                <option value="off">{t('toolBuilder.render.modeOff')}</option>
              </select>
            </div>

            {slotConfig.mode === 'template' && (
              <div className="mt-2">
                <label className="block text-xs text-ide-muted mb-1">{t('toolBuilder.render.template')}</label>
                <select
                  value={slotConfig.template_id || ''}
                  onChange={(e) => updateSlotConfig(slot.key, 'template_id', e.target.value)}
                  className="input-sm w-full"
                >
                  <option value="">{t('toolBuilder.render.pleaseSelect')}</option>
                  {templates.map((tpl: any) => (
                    <option key={tpl.name} value={tpl.name}>
                      {tpl.label}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}


/**
 * Raw JSON Editor Tab
 */
function JsonTab({ formData, onUpdate }: { formData: any; onUpdate: any }) {
  const { t } = useTranslation()
  // Construct initial JSON from formData to represent UTCP Manual
  const [jsonStr, setJsonStr] = useState(() => {
    const base = formData.definition || {}
    const manual = {
      ...base,
      // Overlay UI fields
      name: formData.name,
      display_name: formData.display_name || base.display_name,
      description: formData.description || base.description,
      category: formData.category || base.category,
      tool_provider: formData.definition.tool_provider,

      // UI uses input_schema, store back as inputs
      inputs: formData.definition.input_schema,

      // Preserve outputs if it exists in base, else construct from default
      outputs: base.outputs || { type: formData.output_type },

      // Preserve tags if they exist at top level, or from UI
      tags: formData.tags?.length > 0 ? formData.tags : base.tags,

      metadata: {
        ...(base.metadata || {}),
        // Don't duplicate tags into metadata if we are using top-level
      }
    }

    // Clean up internal UI fields
    if (manual.input_schema) delete manual.input_schema;

    return JSON.stringify(manual, null, 2)
  })

  // Local validity state
  const [error, setError] = useState<string | null>(null)
  const [isValid, setIsValid] = useState(true)

  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const val = e.target.value
    setJsonStr(val)
    try {
      const parsed = JSON.parse(val)
      setIsValid(true)
      setError(null)
      // Call parent updater
      onUpdate(parsed)
    } catch (err) {
      setIsValid(false)
      setError((err as Error).message)
    }
  }

  return (
    <div className="h-full flex flex-col gap-2 relative">
      <div className="flex items-center justify-between px-1">
        <div className="flex items-center gap-2">
          <FileJson size={14} className="text-ide-accent" />
          <label className="text-xs font-medium text-ide-text">{t('toolBuilder.json.title')}</label>
        </div>
      <div className={`text-xs ${isValid ? 'text-green-400' : 'text-red-400'}`}>
          {isValid ? t('toolBuilder.json.valid') : t('toolBuilder.json.invalid')}
        </div>
      </div>
      <div className="px-2 py-2 border border-ide-border rounded">
        <p className="text-2xs text-ide-text mb-1">{t('toolBuilder.json.quickGuideTitle')}</p>
        <div className="text-2xs text-ide-muted space-y-0.5">
          <p>• <code className="text-ide-accent">${'{'}inputs.query{'}'}</code> {t('toolBuilder.json.quickGuideLineInputs')}</p>
          <p>• <code className="text-ide-accent">${'{'}env.OPENAI_API_KEY{'}'}</code> {t('toolBuilder.json.quickGuideLineEnv')}</p>
          <p>• <code className="text-ide-accent">${'{'}attachments.images[0].base64{'}'}</code> {t('toolBuilder.json.quickGuideLineAttachments')}</p>
          <p>• <code className="text-ide-accent">{'{'}user_id{'}'}</code> {t('toolBuilder.json.quickGuideLineUrlPath')}</p>
          <p>• {t('toolBuilder.json.quickGuideLineWholeManual')}</p>
        </div>
      </div>
      <div className="flex-1 relative border border-ide-border rounded overflow-hidden">
        <textarea
          value={jsonStr}
          onChange={handleChange}
          className="w-full h-full bg-ide-bg p-3 font-mono text-xs focus:outline-none resize-none leading-relaxed"
          spellCheck={false}
        />
        {error && (
          <div className="absolute bottom-4 left-4 right-4 bg-red-900/90 text-red-100 px-3 py-2 rounded text-xs border border-red-700/50 backdrop-blur-sm">
            <span className="font-semibold mr-2">{t('toolBuilder.json.syntaxError')}:</span>
            {error}
          </div>
        )}
      </div>
      <div className="text-2xs text-ide-muted px-1">
        * {t('toolBuilder.json.autoSyncHint')}
      </div>
    </div>
  )
}

export default ToolBuilderModal
