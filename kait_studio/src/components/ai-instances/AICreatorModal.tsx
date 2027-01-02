import { useState, useEffect, type ChangeEvent, type KeyboardEvent } from 'react'
import { X, Sparkles, Bot, Loader2, CheckCircle2, AlertCircle, LayoutTemplate } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import apiClient, { type TemplateCatalogEntry } from '../../api/client'
import {
  invalidateAICatalogResourceCaches,
  loadAIInstancesCached,
} from '../../resources/aiCatalogResource'
import useStore from '../../stores/useStore'
import MarkdownStudio from '../common/MarkdownStudio'
import ExpandedEditorModal, { ExpandEditorButton } from '../common/ExpandedEditorModal'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'

/**
 * AICreatorModal Types
 */
interface CreatorOptions {
  preferred_model: string
  preferred_provider: string
  max_nodes: number
  min_quality_threshold: number
}

interface GraphSummary {
  total_nodes?: number
  complexity?: string
}

interface CreationResult {
  ai_instance_id: string
  name: string
  status?: string
  predicted_quality: number
  graph_summary?: GraphSummary
  source: 'generated' | 'template'
  warnings?: string[]
}

interface AIInstance {
  ai_instance_id: string
  name: string
  status?: string
  [key: string]: unknown
}

interface StoreState {
  aiCreatorModalOpen: boolean
  closeAICreatorModal: () => void
  setCurrentAI: (ai: AIInstance) => void
  loadGraph: (aiInstanceId: string) => Promise<void>
  setAiInstances: (instances: AIInstance[]) => void
}

interface ApiError {
  response?: {
    data?: {
      detail?: string
    }
  }
  message?: string
}

function isFullStateTemplate(template: TemplateCatalogEntry): boolean {
  const exportData = (template.payload || {}).export_data
  return template.family === 'ai_blueprint'
    && (template.payload || {}).snapshot_kind === 'ai_full_state'
    && typeof exportData === 'object'
    && exportData !== null
}

function buildTemplatePrompt(template: TemplateCatalogEntry): string {
  const payloadSummary = JSON.stringify(template.payload || {}, null, 2)
  return [
    `Use Template Catalog entry: ${template.name}`,
    template.description ? `Description: ${template.description}` : null,
    `Family: ${template.family}`,
    `Category: ${template.category}`,
    'Materialize or adapt this as the starting point if supported by the backend owner.',
    'Payload:',
    payloadSummary,
  ].filter(Boolean).join('\n')
}

/**
 * AICreatorModal - Phase 6: 자연어로 AI Create
 *
 * 사용자가 자연어로 AI 요구사항을 Input하면
 * 백엔드가 자동으로 AI Instance를 Create합니다.
 *
 * 예: "고객 문의에 응대하는 AI 만들어줘"
 */
function AICreatorModal() {
  const {
    aiCreatorModalOpen,
    closeAICreatorModal,
    setCurrentAI,
    loadGraph,
    setAiInstances,
  } = useStore((state) => ({
    aiCreatorModalOpen: (state as any).aiCreatorModalOpen as boolean,
    closeAICreatorModal: (state as any).closeAICreatorModal as () => void,
    setCurrentAI: (state as any).setCurrentAI as (ai: AIInstance) => void,
    loadGraph: (state as any).loadGraph as (aiInstanceId: string) => Promise<void>,
    setAiInstances: (state as any).setAiInstances as (instances: AIInstance[]) => void,
  }), shallow) as StoreState

  const [userRequest, setUserRequest] = useState('')
  const [options, setOptions] = useState<CreatorOptions>({
    preferred_model: 'gpt-4o',
    preferred_provider: 'openai',
    max_nodes: 10,
    min_quality_threshold: 0.6,
  })

  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<CreationResult | null>(null)
  const [requestExpanded, setRequestExpanded] = useState(false)
  const [aiTemplates, setAiTemplates] = useState<TemplateCatalogEntry[]>([])
  const [aiTemplatesLoading, setAiTemplatesLoading] = useState(false)
  const [materializingTemplateId, setMaterializingTemplateId] = useState<string | null>(null)

  useEffect(() => {
    if (!aiCreatorModalOpen) return
    let cancelled = false
    setAiTemplatesLoading(true)
    Promise.all([
      apiClient.listTemplateFamily('ai_blueprint', { scope: 'all', status: 'active' }).catch(() => [] as TemplateCatalogEntry[]),
      apiClient.listTemplateFamily('ai_profile', { scope: 'all', status: 'active' }).catch(() => [] as TemplateCatalogEntry[]),
    ])
      .then(([blueprints, profiles]) => {
        if (!cancelled) setAiTemplates([...blueprints, ...profiles])
      })
      .finally(() => {
        if (!cancelled) setAiTemplatesLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [aiCreatorModalOpen])

  // ESC 키로 Close
  useEffect(() => {
    const handleEsc = (e: globalThis.KeyboardEvent) => {
      if (e.key === 'Escape' && aiCreatorModalOpen && !loading) {
        handleClose()
      }
    }
    window.addEventListener('keydown', handleEsc)
    return () => window.removeEventListener('keydown', handleEsc)
  }, [aiCreatorModalOpen, loading])

  // 모달 열릴 때 Reset
  useEffect(() => {
    if (aiCreatorModalOpen) {
      setUserRequest('')
      setError(null)
      setResult(null)
      setRequestExpanded(false)
    }
  }, [aiCreatorModalOpen])

  const handleClose = () => {
    if (!loading) {
      setRequestExpanded(false)
      closeAICreatorModal()
    }
  }
  const overlayDismiss = useOverlayDismissGuard(handleClose, { enabled: !loading })

  const handleCreate = async () => {
    if (!userRequest.trim()) {
      setError('Please enter AI requirements.')
      return
    }

    setLoading(true)
    setError(null)
    setResult(null)

    try {
      const response = await apiClient.createAIFromNaturalLanguage({
        message: userRequest,
        options,
      }) as unknown as CreationResult

      setResult(response)

      // AI Instances 목록 업데이트
      invalidateAICatalogResourceCaches()
      const updatedAIInstances = await loadAIInstancesCached({ force: true }) as AIInstance[]
      setAiInstances(Array.isArray(updatedAIInstances) ? updatedAIInstances : [])

    } catch (err) {
      console.error('[AICreatorModal] Error:', err)
      const apiError = err as ApiError
      setError(apiError.response?.data?.detail || apiError.message || 'Failed to create AI.')
    } finally {
      setLoading(false)
    }
  }

  const handleMaterializeTemplate = async (template: TemplateCatalogEntry) => {
    setMaterializingTemplateId(template.template_id)
    setLoading(true)
    setError(null)
    setResult(null)

    try {
      const materialized = await apiClient.materializeTemplate({
        template_id: template.template_id,
        target_type: 'ai_instance',
        new_name: `${template.name} Copy`,
        skip_existing: true,
      })
      const aiInstanceId = String(materialized.target_id || '')
      const ai = aiInstanceId ? await apiClient.getAIInstance(aiInstanceId) : null

      setResult({
        ai_instance_id: aiInstanceId,
        name: ai?.name || template.name,
        status: 'active',
        predicted_quality: 1,
        graph_summary: {
          total_nodes: Array.isArray((materialized.patch_preview || {}).nodes)
            ? ((materialized.patch_preview || {}).nodes as unknown[]).length
            : undefined,
          complexity: 'template',
        },
        source: 'template',
        warnings: Array.isArray(materialized.warnings) ? materialized.warnings.filter(Boolean) : [],
      })

      invalidateAICatalogResourceCaches()
      const updatedAIInstances = await loadAIInstancesCached({ force: true }) as AIInstance[]
      setAiInstances(Array.isArray(updatedAIInstances) ? updatedAIInstances : [])
    } catch (err) {
      console.error('[AICreatorModal] Template materialize error:', err)
      const apiError = err as ApiError
      setError(apiError.response?.data?.detail || apiError.message || 'Failed to load AI template.')
    } finally {
      setLoading(false)
      setMaterializingTemplateId(null)
    }
  }

  const handleTemplateClick = (template: TemplateCatalogEntry) => {
    if (isFullStateTemplate(template)) {
      void handleMaterializeTemplate(template)
      return
    }
    setUserRequest(buildTemplatePrompt(template))
  }

  const handleOpenAI = async () => {
    if (!result?.ai_instance_id) return

    try {
      // AI Instance 객체 구성 (store가 객체를 기대함)
      const aiInstance: AIInstance = {
        ai_instance_id: result.ai_instance_id,
        name: result.name,
        status: result.status || 'active',
      }

      // AI Instance 로드
      setCurrentAI(aiInstance)
      await loadGraph(result.ai_instance_id)

      // 모달 Close
      closeAICreatorModal()
    } catch (err) {
      console.error('[AICreatorModal] Failed to open AI:', err)
      setError('Failed to open AI.')
    }
  }

  if (!aiCreatorModalOpen) return null

  return (
    <div
      className="modal-overlay-heavy"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* 배경 오버레이 (클릭 영역) */}
      <div
        className="absolute inset-0"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* 모달 */}
      <div className="relative mx-2 max-h-[calc(100vh-1rem)] w-full max-w-3xl overflow-hidden rounded-[28px] border border-ide-border bg-ide-bg animate-scale-in sm:mx-4 sm:rounded-xl">
        {/* 헤더 */}
        <div className="flex items-center justify-between border-b border-ide-border px-4 py-4 sm:p-6">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-full bg-gradient-to-br from-purple-500 to-pink-500 flex items-center justify-center">
              <Sparkles size={20} className="text-white" />
            </div>
            <div>
              <h2 className="text-lg font-semibold text-ide-text">Create AI</h2>
              <p className="text-xs text-ide-muted">Create AI using natural language</p>
            </div>
          </div>

          <button
            onClick={handleClose}
            disabled={loading}
            className="p-1.5 rounded hover:bg-ide-hover text-ide-muted hover:text-ide-text transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            <X size={18} />
          </button>
        </div>

        {/* 내용 */}
        <div className="max-h-[calc(100vh-7.5rem)] overflow-y-auto p-4 space-y-5 sm:max-h-none sm:p-6 sm:space-y-6">
          {/* 결과 표시 (Success 시) */}
          {result ? (
            <div className="space-y-4">
              {/* Success 메시지 */}
              <div className="flex items-start gap-3 p-4 bg-green-500/10 border border-green-500/20 rounded-lg">
                <CheckCircle2 size={20} className="text-green-500 mt-0.5 flex-shrink-0" />
                <div className="flex-1">
                  <h3 className="font-medium text-ide-text mb-1">AI created successfully!</h3>
                  <p className="text-sm text-ide-muted">{result.name}</p>
                </div>
              </div>

              {result.warnings && result.warnings.length > 0 && (
                <div role="status" className="flex items-start gap-3 p-4 bg-amber-500/10 border border-amber-500/20 rounded-lg">
                  <AlertCircle size={20} className="text-amber-500 mt-0.5 flex-shrink-0" />
                  <div className="flex-1">
                    <h4 className="font-medium text-amber-500 mb-1">Needs attention before the first conversation</h4>
                    <ul className="list-disc space-y-1 pl-4 text-sm text-ide-muted">
                      {result.warnings.map((warning, index) => (
                        <li key={index}>{warning}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}

              {/* AI Info */}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 sm:gap-4">
                <div className="p-3 bg-ide-panel rounded-lg border border-ide-border">
                  <div className="text-xs text-ide-muted mb-1">yesang pumjil</div>
                  <div className="text-lg font-semibold text-ide-text">
                    {(result.predicted_quality * 100).toFixed(0)}%
                  </div>
                </div>

                <div className="p-3 bg-ide-panel rounded-lg border border-ide-border">
                  <div className="text-xs text-ide-muted mb-1">Graph gujo</div>
                  <div className="text-lg font-semibold text-ide-text">
                    {result.graph_summary?.total_nodes || 0} nodes
                  </div>
                </div>

                <div className="p-3 bg-ide-panel rounded-lg border border-ide-border">
                  <div className="text-xs text-ide-muted mb-1">Complexity</div>
                  <div className="text-sm font-medium text-ide-text">
                    {result.graph_summary?.complexity || 'simple'}
                  </div>
                </div>

                <div className="p-3 bg-ide-panel rounded-lg border border-ide-border">
                  <div className="text-xs text-ide-muted mb-1">Generation mode</div>
                  <div className="text-sm font-medium text-ide-text">
                    {result.source === 'generated' ? 'LLM Create' : 'Template'}
                  </div>
                </div>
              </div>

              {/* 버튼 */}
              <div className="flex flex-col gap-3 sm:flex-row">
                <button
                  onClick={handleClose}
                  className="btn-secondary flex-1 py-2.5"
                >
                  Close
                </button>
                <button
                  onClick={handleOpenAI}
                  className="btn-primary flex-1 py-2.5 flex items-center justify-center gap-2"
                >
                  <Bot size={16} />
                  Open AI
                </button>
              </div>
            </div>
          ) : (
            <>
              {(aiTemplatesLoading || aiTemplates.length > 0) && (
                <div className="rounded-2xl border border-ide-border p-3 sm:p-4">
                  <div className="mb-2 flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2 text-sm font-semibold text-ide-text">
                      <LayoutTemplate size={15} className="text-ide-accent" />
                      Template Catalog
                    </div>
                    {aiTemplatesLoading && (
                      <span className="inline-flex items-center gap-1 text-xs text-ide-muted">
                        <Loader2 size={12} className="animate-spin" /> Loading
                      </span>
                    )}
                  </div>
                  <p className="mb-3 text-xs text-ide-muted">
                    AI blueprint/profile templates are read through the unified catalog. Selection seeds the natural-language creation request.
                  </p>
                  <div className="flex flex-wrap gap-2">
                    {aiTemplates.map((template) => (
                      <button
                        key={template.template_id}
                        type="button"
                        onClick={() => handleTemplateClick(template)}
                        disabled={loading}
                        className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-ide-border bg-ide-bg px-3 py-1.5 text-xs font-medium text-ide-text transition-colors hover:bg-ide-hover disabled:opacity-50"
                        title={template.description || template.name}
                      >
                        {materializingTemplateId === template.template_id ? (
                          <Loader2 size={12} className="shrink-0 animate-spin text-ide-accent" />
                        ) : (
                          <Sparkles size={12} className="shrink-0 text-ide-accent" />
                        )}
                        <span className="truncate">{template.name}</span>
                        <span className="text-ide-muted">· {isFullStateTemplate(template) ? 'full-state' : template.family}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {/* Input 폼 */}
              <div className="space-y-4">
                {/* 자연어 Input */}
                <div>
                  <div className="mb-2 flex items-center justify-between gap-2">
                    <label className="block text-sm font-medium text-ide-text">
                      What kind of AI do you want to create?
                    </label>
                    <ExpandEditorButton
                      onClick={() => setRequestExpanded(true)}
                      title="Expand editor"
                    />
                  </div>
                  <textarea
                    value={userRequest}
                    onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setUserRequest(e.target.value)}
                    onKeyDown={(e: KeyboardEvent<HTMLTextAreaElement>) => {
                      if (e.key === 'Enter' && e.ctrlKey && !loading) {
                        handleCreate()
                      }
                    }}
                    placeholder="Example: Create an AI that handles customer inquiries, classifies intent, and answers using FAQ context."
                    className="w-full min-h-[160px] px-4 py-3 bg-ide-panel border border-ide-border rounded-lg text-ide-text placeholder-ide-muted focus:outline-none focus:ring-2 focus:ring-ide-accent resize-y"
                    disabled={loading}
                  />
                  <div className="flex items-center justify-between mt-2">
                    <p className="text-xs text-ide-muted">
                      Ctrl+Enter to create</p>
                    <p className="text-xs text-ide-muted">
                      {userRequest.length} / 500
                    </p>
                  </div>
                </div>

                {/* Advanced options (접기/펼치기) */}
                <details className="group">
                  <summary className="cursor-pointer text-sm font-medium text-ide-muted hover:text-ide-text transition-colors flex items-center gap-2">
                    <span>Advanced options</span>
                    <svg className="w-4 h-4 transition-transform group-open:rotate-180" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
                    </svg>
                  </summary>

                  <div className="mt-4 space-y-3 pl-4 border-l-2 border-ide-border">
                    <div className="grid grid-cols-2 gap-3">
                      <div>
                        <label className="block text-xs font-medium text-ide-muted mb-1">
                          LLM Model</label>
                        <select
                          value={options.preferred_model}
                          onChange={(e: ChangeEvent<HTMLSelectElement>) => setOptions({ ...options, preferred_model: e.target.value })}
                          className="w-full px-3 py-2 bg-ide-panel border border-ide-border rounded text-sm text-ide-text focus:outline-none focus:ring-2 focus:ring-ide-accent"
                          disabled={loading}
                        >
                          <option value="gpt-4o">GPT-4o</option>
                          <option value="gpt-4o-mini">GPT-4o Mini</option>
                          <option value="claude-3.5-sonnet">Claude 3.5 Sonnet</option>
                          <option value="gemini-1.5-pro">Gemini 1.5 Pro</option>
                        </select>
                      </div>

                      <div>
                        <label className="block text-xs font-medium text-ide-muted mb-1">
                          Minimum quality threshold
                        </label>
                        <input
                          type="number"
                          value={options.min_quality_threshold}
                          onChange={(e: ChangeEvent<HTMLInputElement>) => setOptions({ ...options, min_quality_threshold: parseFloat(e.target.value) })}
                          min="0"
                          max="1"
                          step="0.1"
                          className="w-full px-3 py-2 bg-ide-panel border border-ide-border rounded text-sm text-ide-text focus:outline-none focus:ring-2 focus:ring-ide-accent"
                          disabled={loading}
                        />
                      </div>
                    </div>
                  </div>
                </details>
              </div>

              {/* 에러 메시지 */}
              {error && (
                <div className="flex items-start gap-3 p-4 bg-red-500/10 border border-red-500/20 rounded-lg">
                  <AlertCircle size={20} className="text-red-500 mt-0.5 flex-shrink-0" />
                  <div className="flex-1">
                    <h4 className="font-medium text-red-500 mb-1">Error</h4>
                    <p className="text-sm text-ide-muted">{error}</p>
                  </div>
                </div>
              )}

              {/* 버튼 */}
              <div className="flex gap-3">
                <button
                  onClick={handleClose}
                  disabled={loading}
                  className="btn-secondary flex-1 py-2.5 disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  Cancel
                </button>
                <button
                  onClick={handleCreate}
                  disabled={loading || !userRequest.trim()}
                  className="btn-primary flex-1 py-2.5 flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {loading ? (
                    <>
                      <Loader2 size={16} className="animate-spin" />
                      Creating...
                    </>
                  ) : (
                    <>
                      <Sparkles size={16} />
                      Create AI
                    </>
                  )}
                </button>
              </div>
            </>
          )}
        </div>

        {/* 안내 메시지 (하단) */}
        {!result && (
          <div className="px-6 pb-6">
            <div className="p-3 bg-blue-500/10 border border-blue-500/20 rounded-lg">
              <p className="text-xs text-ide-muted">
                <strong className="text-ide-text">Tip:</strong> the more specific your requirements are, the better the generated AI will be. Example: "Classify customer inquiries, search FAQ, then respond."</p>
            </div>
          </div>
        )}
      </div>

      <ExpandedEditorModal
        open={requestExpanded}
        onClose={() => setRequestExpanded(false)}
        title="AI Request Studio"
        subtitle="Live markdown write + preview"
        closeLabel="Close"
      >
        <MarkdownStudio
          value={userRequest}
          onChange={setUserRequest}
          placeholder="Create an AI for customer support, intent classification, and FAQ-grounded answers..."
          initialMode="live"
          allowPreviewQuickEdit
          minHeight={520}
          className="h-full min-h-0 markdown-studio-editor markdown-studio-editor--expanded"
        />
      </ExpandedEditorModal>
    </div>
  )
}

export default AICreatorModal
