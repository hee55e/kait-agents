import { useState, useEffect, useMemo, useCallback, type ChangeEvent, type MouseEvent } from 'react'
import {
  Settings, Database, RefreshCw, CheckCircle, XCircle,
  Clock, AlertCircle, Loader2, ChevronDown, Info,
  Check, Square, Search, FileText, Brain,
  type LucideIcon
} from 'lucide-react'
import clsx from 'clsx'
import apiClient from '../../../api/client'
import type { CorpusAutoIndexResponse, CorpusEmbeddingRuntimeResponse, RagScopesRuntimeResponse, RagScopeRuntime, RagScopeSettingUpdate } from '../../../api/corpusEmbedding.contract'
import useNeuralStore, { selectNeuralProcessorState } from '../../../stores/neuralStore'
import { useTranslation } from '../../../locales'

/** Neural imprint type */
interface NeuralImprint {
  imprint_id: string
  name: string
  content?: string
  node_type?: string
  imprint_type?: string
  embed_enabled?: boolean
  embedding_status?: 'embedded' | 'mined' | 'failed' | 'pending'
}

/** Embed stats type */
interface EmbedStats {
  total?: number
  embedded?: number
  pending?: number
  failed?: number
  disabled?: number
}

/** Component props */
interface EmbeddingSettingsPanelProps {
  processorId?: string
}

/** Stat card props */
interface StatCardProps {
  label: string
  value: number
  icon: LucideIcon
  color: string
  subtext?: string | null
}

/**
 * EmbeddingSettingsPanel - 임베딩 Settings 패널
 */
function EmbeddingSettingsPanel({ processorId }: EmbeddingSettingsPanelProps) {
  const { t } = useTranslation()
  const {
    fetchEmbedStats,
    embedStats,
    isStatsLoading,
    reindexAll,
    reindexSingle,
    neuralImprints,
    fetchNeuralImprints,
    toggleEmbedEnabled,
    enableEmbedding,
    disableEmbedding,
    deleteNeuralImprint,
    isMutating
  } = useNeuralStore((state: any) => {
    const scoped = selectNeuralProcessorState(state, processorId)
    return {
      fetchEmbedStats: state.fetchEmbedStats,
      embedStats: scoped.embedStats,
      isStatsLoading: scoped.isStatsLoading,
      reindexAll: state.reindexAll,
      reindexSingle: state.reindexSingle,
      neuralImprints: scoped.neuralImprints,
      fetchNeuralImprints: state.fetchNeuralImprints,
      toggleEmbedEnabled: state.toggleEmbedEnabled,
      enableEmbedding: state.enableEmbedding,
      disableEmbedding: state.disableEmbedding,
      deleteNeuralImprint: state.deleteNeuralImprint,
      isMutating: scoped.isMutating,
    }
  }) as any

  // 로컬 상태
  const [embeddingRuntime, setEmbeddingRuntime] = useState<CorpusEmbeddingRuntimeResponse | null>(null)
  const [isRuntimeLoading, setIsRuntimeLoading] = useState(false)
  const [runtimeLoadFailed, setRuntimeLoadFailed] = useState(false)
  const [isReindexing, setIsReindexing] = useState(false)
  const [showAdvanced, setShowAdvanced] = useState(false)

  // 자동 인덱싱 스위치 (프로세서 단위)
  const [autoIndex, setAutoIndex] = useState<CorpusAutoIndexResponse | null>(null)
  const [isAutoIndexLoading, setIsAutoIndexLoading] = useState(false)
  const [autoIndexLoadFailed, setAutoIndexLoadFailed] = useState(false)
  const [isAutoIndexSaving, setIsAutoIndexSaving] = useState(false)

  // RAG 스코프 3줄 (코퍼스/세션/레포) — 설정이 아니라 실측 상태
  const [ragScopes, setRagScopes] = useState<RagScopesRuntimeResponse | null>(null)
  const [isScopesLoading, setIsScopesLoading] = useState(false)
  const [scopesLoadFailed, setScopesLoadFailed] = useState(false)
  // Which scope is mid-save, so a toggle cannot be pressed twice on one round trip.
  const [savingScope, setSavingScope] = useState<string | null>(null)
  const [expandedScope, setExpandedScope] = useState<string | null>(null)
  // Per-scope identity drafts, seeded from what the scope resolves to right now.
  const [scopeDrafts, setScopeDrafts] = useState<
    Record<string, { provider: string; model: string; dimension: string }>
  >({})

  // 임베딩 대상 관리 상태
  const [targetSearch, setTargetSearch] = useState('')
  const [selectedTargets, setSelectedTargets] = useState<Set<string>>(new Set())
  const [isBatchUpdating, setIsBatchUpdating] = useState(false)
  const [embeddingInProgressIds, setEmbeddingInProgressIds] = useState<Set<string>>(new Set())

  const loadEmbeddingRuntime = useCallback(async () => {
    if (!processorId) {
      setEmbeddingRuntime(null)
      return
    }

    setIsRuntimeLoading(true)
    setRuntimeLoadFailed(false)
    try {
      setEmbeddingRuntime(await apiClient.getCorpusEmbeddingRuntime(processorId))
    } catch (error) {
      console.error('Failed to load embedding runtime:', error)
      setRuntimeLoadFailed(true)
    } finally {
      setIsRuntimeLoading(false)
    }
  }, [processorId])

  const loadAutoIndex = useCallback(async () => {
    if (!processorId) {
      setAutoIndex(null)
      return
    }

    setIsAutoIndexLoading(true)
    setAutoIndexLoadFailed(false)
    try {
      setAutoIndex(await apiClient.getCorpusAutoIndex(processorId))
    } catch (error) {
      console.error('Failed to load corpus auto-index:', error)
      setAutoIndexLoadFailed(true)
    } finally {
      setIsAutoIndexLoading(false)
    }
  }, [processorId])

  const loadRagScopes = useCallback(async () => {
    if (!processorId) {
      setRagScopes(null)
      return
    }

    setIsScopesLoading(true)
    setScopesLoadFailed(false)
    try {
      setRagScopes(await apiClient.getRagScopesRuntime(processorId))
    } catch (error) {
      console.error('Failed to load RAG scopes runtime:', error)
      setScopesLoadFailed(true)
    } finally {
      setIsScopesLoading(false)
    }
  }, [processorId])

  // 스코프 설정 저장 — 응답이 갱신된 투영이므로 다시 조회하지 않는다.
  const handleScopeUpdate = useCallback(
    async (scope: 'corpus' | 'session' | 'repo', update: RagScopeSettingUpdate) => {
      if (!processorId || savingScope) return
      setSavingScope(scope)
      try {
        setRagScopes(await apiClient.setRagScopeSetting(processorId, scope, update))
      } catch (error) {
        console.error('Failed to save RAG scope setting:', error)
        alert(t('embeddingSettings.scopes.saveFailed'))
        // 저장되지 않았는데 저장된 것처럼 보이면 안 된다.
        await loadRagScopes()
      } finally {
        setSavingScope(null)
      }
    },
    [processorId, savingScope, loadRagScopes, t]
  )

  const openScopeDetails = useCallback((scope: RagScopeRuntime) => {
    setExpandedScope(current => (current === scope.scope ? null : scope.scope))
    setScopeDrafts(current => ({
      ...current,
      [scope.scope]: {
        provider: scope.effective_provider ?? '',
        model: scope.effective_model ?? '',
        dimension: scope.effective_dimensions != null ? String(scope.effective_dimensions) : '',
      },
    }))
  }, [])

  const applyScopeIdentity = useCallback(
    (scope: RagScopeRuntime) => {
      const draft = scopeDrafts[scope.scope]
      if (!draft) return
      const update: RagScopeSettingUpdate = {}
      if (draft.provider.trim()) update.embedding_provider = draft.provider.trim()
      if (draft.model.trim()) update.embedding_model = draft.model.trim()
      const dimension = Number(draft.dimension)
      if (draft.dimension.trim() && Number.isFinite(dimension) && dimension > 0) {
        update.embedding_dimension = Math.trunc(dimension)
      }
      // 바꿀 것이 없으면 요청을 보내지 않는다: 빈 PUT은 "변경 없음"이다.
      if (Object.keys(update).length === 0) return
      void handleScopeUpdate(scope.scope, update)
    },
    [scopeDrafts, handleScopeUpdate]
  )

  const handleToggleAutoIndex = async (nextEnabled: boolean) => {
    if (!processorId || isAutoIndexSaving) return

    // Optimistic, but reverted from the server response on failure so the
    // switch never claims a state the backend did not persist.
    const previous = autoIndex
    setAutoIndex(current => (current ? { ...current, enabled: nextEnabled } : current))
    setIsAutoIndexSaving(true)
    try {
      setAutoIndex(await apiClient.setCorpusAutoIndex(processorId, nextEnabled))
    } catch (error) {
      console.error('Failed to save corpus auto-index:', error)
      setAutoIndex(previous)
      alert(t('embeddingSettings.autoIndex.toggleFailed'))
    } finally {
      setIsAutoIndexSaving(false)
    }
  }

  // 컴포넌트 마운트 시 통계와 실제 process embedding runtime 로드
  useEffect(() => {
    if (processorId) {
      fetchEmbedStats(processorId)
      void loadEmbeddingRuntime()
      void loadAutoIndex()
      void loadRagScopes()
    }
  }, [processorId, fetchEmbedStats, loadEmbeddingRuntime, loadAutoIndex, loadRagScopes])

  // Search 필터링된 임프린트 목록 (Tags 노드 제외)
  const filteredImprints = useMemo(() => {
    const nonTagImprints = neuralImprints.filter((imp: any) => imp.node_type !== 'tag')
    if (!targetSearch) return nonTagImprints
    const query = targetSearch.toLowerCase()
    return nonTagImprints.filter((imp: any) =>
      imp.name?.toLowerCase().includes(query) ||
      imp.content?.toLowerCase().includes(query)
    )
  }, [neuralImprints, targetSearch])

  // Select All/Clear
  const handleSelectAll = useCallback((selectAll: boolean) => {
    if (selectAll) {
      setSelectedTargets(new Set(filteredImprints.map((i: any) => i.imprint_id)))
    } else {
      setSelectedTargets(new Set())
    }
  }, [filteredImprints])

  // 개별 Select 토글
  const handleToggleSelectTarget = useCallback((imprintId: string) => {
    setSelectedTargets(prev => {
      const newSet = new Set(prev)
      if (newSet.has(imprintId)) {
        newSet.delete(imprintId)
      } else {
        newSet.add(imprintId)
      }
      return newSet
    })
  }, [])

  // 임베딩 실행 (공통 유틸리티)
  const runReindex = async (showConfirm = false): Promise<boolean> => {
    if (!processorId) return false
    if (showConfirm && !confirm(t('embeddingSettings.confirm.reembedAll'))) {
      return false
    }

    setIsReindexing(true)
    try {
      const result = await reindexAll(processorId)
      if (result?.status === 'completed') {
        const msg = result.failed && result.failed > 0
          ? t('embeddingSettings.alerts.reembedCompletedWithFailed', { processed: result.processed || 0, failed: result.failed || 0 })
          : t('embeddingSettings.alerts.reembedCompleted', { processed: result.processed || 0 })
        alert(msg)
      } else if (result?.status === 'no_targets') {
        alert(t('embeddingSettings.alerts.noTargets'))
      } else if (result?.status === 'skipped') {
        alert(t('embeddingSettings.alerts.memoryDisabled'))
      }
      await Promise.all([
        fetchEmbedStats(processorId),
        fetchNeuralImprints(processorId)
      ])
      return true
    } catch (error) {
      console.error('Re-embedding request failed:', error)
      alert(t('embeddingSettings.alerts.reembedRequestFailed'))
      return false
    } finally {
      setIsReindexing(false)
    }
  }

  // Select된 항목 일괄 임베딩 Enable/Disable
  const handleBatchEmbedToggle = async (embedEnabled: boolean) => {
    if (selectedTargets.size === 0 || !processorId) return

    const confirmMsg = embedEnabled
      ? t('embeddingSettings.confirm.enableSelected', { count: selectedTargets.size })
      : t('embeddingSettings.confirm.disableSelected', { count: selectedTargets.size })
    if (!confirm(confirmMsg)) return

    setIsBatchUpdating(true)
    const targetIds = Array.from(selectedTargets)

    try {
      // 1. 먼저 모든 Select 항목의 embed_enabled 상태 변경
      await Promise.allSettled(
        targetIds.map(imprintId =>
          toggleEmbedEnabled(processorId, imprintId, embedEnabled, false)
        )
      )

      // 2. Enable인 경우, Select된 항목들만 개별 임베딩 (전체 임베딩 X)
      if (embedEnabled) {
        const runNow = confirm(t('embeddingSettings.confirm.runSelectedNow'))
        if (runNow) {
          // Select된 항목들에 대해 개별 reindex 실행
          setEmbeddingInProgressIds(new Set(targetIds))
          const results = await Promise.allSettled(
            targetIds.map(imprintId => reindexSingle(processorId, imprintId))
          )
          setEmbeddingInProgressIds(new Set())

          const succeeded = results.filter(r => r.status === 'fulfilled').length
          const failed = results.filter(r => r.status === 'rejected').length
          if (failed > 0) {
            alert(t('embeddingSettings.alerts.selectedCompletedWithFailed', { succeeded, failed }))
          } else {
            alert(t('embeddingSettings.alerts.selectedCompleted', { succeeded }))
          }
        }
      }

      setSelectedTargets(new Set())
      await Promise.all([
        fetchEmbedStats(processorId),
        fetchNeuralImprints(processorId)
      ])
    } catch (error) {
      console.error('Failed to toggle embedding in bulk:', error)
    } finally {
      setIsBatchUpdating(false)
      setEmbeddingInProgressIds(new Set())
    }
  }

  // 임베딩 Enable + 즉시 임베딩 실행
  const handleEnableEmbedding = async (imprintId: string) => {
    if (!processorId) return
    setEmbeddingInProgressIds(prev => new Set([...prev, imprintId]))

    try {
      await enableEmbedding(processorId, imprintId)
      const result = await reindexSingle(processorId, imprintId)
      await Promise.all([
        fetchEmbedStats(processorId),
        fetchNeuralImprints(processorId)
      ])

      if (result?.status === 'completed') {
        console.log(`Embedding completed:${imprintId}`)
      } else if (result?.status === 'skipped') {
        console.log(`Embedding skipped:${imprintId}`)
      }
    } catch (error) {
      console.error('Embedding Enable Failed:', error)
      alert(t('embeddingSettings.alerts.embeddingFailed'))
    } finally {
      setEmbeddingInProgressIds(prev => {
        const next = new Set(prev)
        next.delete(imprintId)
        return next
      })
    }
  }

  // 임베딩 Disable (ChromaDB 정리)
  const handleDisableEmbedding = async (imprintId: string) => {
    if (!processorId) return
    if (!confirm(t('embeddingSettings.confirm.disableEmbedding'))) {
      return
    }

    try {
      await disableEmbedding(processorId, imprintId)
      await fetchEmbedStats(processorId)
      alert(t('embeddingSettings.alerts.embeddingDisabledSuccess'))
    } catch (error) {
      console.error('Embedding Disable Failed:', error)
      alert(t('embeddingSettings.alerts.disableEmbeddingFailed'))
    }
  }

  // 개별 파일 임베딩
  const handleSingleReindex = async (imprintId: string) => {
    if (!processorId) return
    setIsReindexing(true)
    try {
      const result = await reindexSingle(processorId, imprintId)
      if (result?.status === 'completed') {
        alert(t('embeddingSettings.alerts.singleReindexCompleted', { processed: result.processed || 0 }))
      } else if (result?.status === 'skipped') {
        alert(t('embeddingSettings.alerts.singleReindexSkipped'))
      }
      await fetchEmbedStats(processorId)
    } catch (error) {
      console.error('Embedding Failed:', error)
      alert(t('embeddingSettings.alerts.embeddingFailed'))
    } finally {
      setIsReindexing(false)
    }
  }

  // Delete file (PostgreSQL + ChromaDB 모두 제거)
  const handleDeleteFile = async (imprintId: string) => {
    if (!processorId) return
    if (!confirm(t('embeddingSettings.confirm.deleteFile'))) {
      return
    }

    try {
      await deleteNeuralImprint(processorId, imprintId)
      await fetchEmbedStats(processorId)
      alert(t('embeddingSettings.alerts.fileDeletedSuccess'))
    } catch (error) {
      console.error('Delete file Failed:', error)
      alert(t('embeddingSettings.alerts.fileDeleteFailed'))
    }
  }

  // 임베딩 상태 색상
  const getEmbedStatusColor = (imprint: NeuralImprint): string => {
    if (imprint.embed_enabled === false) return 'bg-gray-500'
    switch (imprint.embedding_status) {
      case 'embedded': return 'bg-green-400'
      case 'mined': return 'bg-purple-400'
      case 'failed': return 'bg-red-400'
      default: return 'bg-yellow-400 animate-pulse'
    }
  }

  const getEmbedStatusText = (imprint: NeuralImprint): string => {
    if (imprint.embed_enabled === false) return t('embeddingSettings.status.inactive')
    switch (imprint.embedding_status) {
      case 'embedded': return t('embeddingSettings.status.done')
      case 'mined': return t('embeddingSettings.status.analyzed')
      case 'failed': return t('embeddingSettings.status.failed')
      default: return t('embeddingSettings.status.waiting')
    }
  }

  const effectiveProvider = embeddingRuntime?.providers.find(
    candidate => candidate.id === embeddingRuntime.provider
  )

  // 전체 재임베딩 (Confirm 다이얼로그 포함)
  const handleReindex = () => runReindex(true)

  // 통계 카드
  const StatCard = ({ label, value, icon: Icon, color, subtext }: StatCardProps) => (
    <div className={clsx(
      'p-4 rounded-xl border',
      `border-${color}-500/30 bg-${color}-500/5`
    )} style={{
      borderColor: `var(--${color}, var(--edge-subtle))`,
      backgroundColor: `color-mix(in srgb, var(--${color}, var(--text-muted)) 5%, transparent)`
    }}>
      <div className="flex items-center justify-between mb-2">
        <span className="text-2xs text-ide-muted uppercase tracking-wider">{label}</span>
        <Icon size={14} className="text-ide-muted" />
      </div>
      <div className="text-2xl font-semibold text-ide-text">{value}</div>
      {subtext && (
        <div className="text-2xs text-ide-muted mt-1">{subtext}</div>
      )}
    </div>
  )

  return (
    <div className="p-6 space-y-8">
      {/* 섹션: 임베딩 통계 */}
      <section>
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-sm font-medium text-ide-text flex items-center gap-2">
            <Database size={16} className="text-ide-accent" />
            {t('embeddingSettings.titles.stats')}</h3>
          <button
            onClick={() => processorId && fetchEmbedStats(processorId)}
            disabled={isStatsLoading}
            className="p-1.5 text-ide-muted hover:text-ide-text rounded transition-colors"
            title={t('common.refresh')}
          >
            <RefreshCw size={14} className={clsx(isStatsLoading && 'animate-spin')} />
          </button>
        </div>

        {isStatsLoading ? (
          <div className="flex items-center justify-center py-8">
            <Loader2 size={24} className="animate-spin text-ide-accent" />
          </div>
        ) : embedStats ? (
          <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
            <StatCard
              label={t('embeddingSettings.stats.total')}
              value={embedStats.total || 0}
              icon={Database}
              color="gray"
            />
            <StatCard
              label={t('embeddingSettings.stats.embedded')}
              value={embedStats.embedded || 0}
              icon={CheckCircle}
              color="green"
              subtext={embedStats.total && embedStats.total > 0
                ? `${Math.round((embedStats.embedded || 0) / embedStats.total * 100)}%`
                : null}
            />
            <StatCard
              label={t('embeddingSettings.stats.waiting')}
              value={embedStats.pending || 0}
              icon={Clock}
              color="yellow"
            />
            <StatCard
              label={t('embeddingSettings.stats.failed')}
              value={embedStats.failed || 0}
              icon={XCircle}
              color="red"
            />
            <StatCard
              label={t('embeddingSettings.stats.inactive')}
              value={embedStats.disabled || 0}
              icon={AlertCircle}
              color="gray"
            />
          </div>
        ) : (
          <div className="p-4 rounded-lg text-center">
            <p className="text-sm text-ide-muted">{t('embeddingSettings.stats.unavailable')}</p>
          </div>
        )}
      </section>

      {/* 섹션: 임베딩 대상 관리 */}
      <section>
        <h3 className="text-sm font-medium text-ide-text flex items-center gap-2 mb-4">
          <FileText size={16} className="text-ide-accent" />
          {t('embeddingSettings.titles.targetManagement')}</h3>

        <div className="p-4 rounded-xl border border-ide-border/50 space-y-4">
          {/* Search 및 Select All */}
          <div className="flex items-center gap-2">
            <div className="flex-1 relative">
              <Search size={14} className="absolute left-2 top-1/2 -translate-y-1/2 text-ide-muted" />
              <input
                type="text"
                value={targetSearch}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setTargetSearch(e.target.value)}
                placeholder={t('embeddingSettings.searchPlaceholder')}
                className="w-full pl-7 pr-2 py-1.5 text-xs bg-ide-bg border border-ide-border rounded focus:border-ide-accent focus:outline-none text-ide-text"
              />
            </div>

            <button
              onClick={() => handleSelectAll(selectedTargets.size !== filteredImprints.length)}
              className={clsx(
                'px-2 py-1.5 text-xs rounded flex items-center gap-1 border transition-colors',
                selectedTargets.size === filteredImprints.length && filteredImprints.length > 0
                  ? 'bg-blue-500/20 text-blue-400 border-blue-500/30'
                  : 'bg-ide-panel border-ide-border text-ide-muted hover:text-ide-text'
              )}
            >
              {selectedTargets.size === filteredImprints.length && filteredImprints.length > 0 ? (
                <Check size={12} />
              ) : (
                <Square size={12} />
              )}
              {t('embeddingSettings.selectAll')}</button>
          </div>

          {/* 임베딩 In progress 배너 */}
          {isReindexing && (
            <div className="flex items-center gap-2 p-2 bg-orange-500/10 border border-orange-500/30 rounded-lg">
              <Loader2 size={14} className="animate-spin text-orange-400" />
              <span className="text-xs text-orange-300">
                {t('embeddingSettings.banners.reindexInProgress')}</span>
            </div>
          )}

          {/* Waiting인 항목이 있을 때 안내 */}
          {!isReindexing && embedStats?.pending && embedStats.pending > 0 && (
            <div className="flex items-center justify-between gap-2 p-2 bg-yellow-500/10 border border-yellow-500/30 rounded-lg">
              <span className="text-xs text-yellow-300">
                {t('embeddingSettings.banners.pendingCount', { count: embedStats.pending })}</span>
              <button
                onClick={() => runReindex(false)}
                className="px-2 py-1 text-2xs rounded bg-yellow-500/20 text-yellow-400 hover:bg-yellow-500/30"
              >
                {t('embeddingSettings.buttons.runEmbeddingNow')}</button>
            </div>
          )}

          {/* Select된 항목 일괄 처리 */}
          {selectedTargets.size > 0 && (
            <div className="flex items-center gap-2 p-2 bg-blue-500/10 border border-blue-500/30 rounded-lg">
              <span className="text-xs text-blue-300 flex-1">
                {t('embeddingSettings.selectedCount', { count: selectedTargets.size })}</span>
              <button
                onClick={() => handleBatchEmbedToggle(true)}
                disabled={isBatchUpdating || isReindexing}
                className="px-2 py-1 text-2xs rounded bg-green-500/20 text-green-400 hover:bg-green-500/30 disabled:opacity-50"
              >
                {isBatchUpdating ? <Loader2 size={12} className="animate-spin" /> : t('embeddingSettings.actions.enable')}
              </button>
              <button
                onClick={() => handleBatchEmbedToggle(false)}
                disabled={isBatchUpdating || isReindexing}
                className="px-2 py-1 text-2xs rounded bg-red-500/20 text-red-400 hover:bg-red-500/30 disabled:opacity-50"
              >
                {isBatchUpdating ? <Loader2 size={12} className="animate-spin" /> : t('embeddingSettings.actions.disable')}
              </button>
            </div>
          )}

          {/* 임프린트 목록 */}
          <div className="max-h-64 overflow-y-auto space-y-1">
            {filteredImprints.length === 0 ? (
              <div className="py-8 text-center text-ide-muted text-xs">
                {targetSearch ? t('embeddingSettings.empty.noSearchResults') : t('embeddingSettings.empty.noKnowledge')}
              </div>
            ) : (
              filteredImprints.map((imprint: any) => (
                <div
                  key={imprint.imprint_id}
                  className={clsx(
                    'flex items-center gap-2 px-2 py-1.5 rounded-lg transition-colors cursor-pointer',
                    '',
                    selectedTargets.has(imprint.imprint_id) && 'bg-blue-500/10'
                  )}
                  onClick={() => handleToggleSelectTarget(imprint.imprint_id)}
                >
                  {/* Select 체크박스 */}
                  <button className="p-0.5 shrink-0">
                    {selectedTargets.has(imprint.imprint_id) ? (
                      <Check size={12} className="text-blue-400" />
                    ) : (
                      <Square size={12} className="text-ide-muted" />
                    )}
                  </button>

                  {/* 타입 아이콘 */}
                  {imprint.imprint_type === 'memory' ? (
                    <Brain size={14} className="text-green-400 shrink-0" />
                  ) : (
                    <FileText size={14} className="text-blue-400 shrink-0" />
                  )}

                  {/* 이름 */}
                  <span className="flex-1 text-xs truncate text-ide-text">
                    {imprint.name}
                  </span>

                  {/* 임베딩 상태 인디케이터 */}
                  <span
                    className={clsx(
                      'w-2 h-2 rounded-full shrink-0',
                      embeddingInProgressIds.has(imprint.imprint_id)
                        ? 'bg-orange-400 animate-pulse'
                        : getEmbedStatusColor(imprint)
                    )}
                    title={embeddingInProgressIds.has(imprint.imprint_id) ? t('embeddingSettings.status.inProgress') : getEmbedStatusText(imprint)}
                  />

                  {/* 임베딩 액션 버튼 그룹 */}
                  <div className="flex gap-1 items-center">
                    {embeddingInProgressIds.has(imprint.imprint_id) ? (
                      <span className="px-2 py-0.5 text-2xs text-orange-400 flex items-center gap-1">
                        <Loader2 size={10} className="animate-spin" />
                        {t('embeddingSettings.status.inProgress')}</span>
                    ) : imprint.embed_enabled === false ? (
                      <button
                        onClick={(e: MouseEvent) => {
                          e.stopPropagation()
                          handleEnableEmbedding(imprint.imprint_id)
                        }}
                        disabled={isMutating || isReindexing}
                        title={t('embeddingSettings.tooltips.enableNow')}
                        className="px-2 py-0.5 text-2xs bg-blue-500/20 text-blue-400 hover:bg-blue-500/30 rounded transition-colors disabled:opacity-50"
                      >
                        {t('embeddingSettings.actions.enable')}
                      </button>
                    ) : (
                      <>
                        <button
                          onClick={(e: MouseEvent) => {
                            e.stopPropagation()
                            handleDisableEmbedding(imprint.imprint_id)
                          }}
                          disabled={isMutating || isReindexing}
                          title={t('embeddingSettings.tooltips.disable')}
                          className="px-2 py-0.5 text-2xs bg-yellow-500/20 text-yellow-400 hover:bg-yellow-500/30 rounded transition-colors disabled:opacity-50"
                        >
                          {t('embeddingSettings.actions.disable')}
                        </button>
                        <button
                          onClick={(e: MouseEvent) => {
                            e.stopPropagation()
                            handleSingleReindex(imprint.imprint_id)
                          }}
                          disabled={isMutating || isReindexing}
                          title={t('embeddingSettings.tooltips.reindex')}
                          className="px-2 py-0.5 text-2xs bg-green-500/20 text-green-400 hover:bg-green-500/30 rounded transition-colors disabled:opacity-50"
                        >
                          {t('embeddingSettings.actions.reindex')}
                        </button>
                      </>
                    )}
                    <button
                      onClick={(e: MouseEvent) => {
                        e.stopPropagation()
                        handleDeleteFile(imprint.imprint_id)
                      }}
                      disabled={isMutating || isReindexing}
                      title={t('embeddingSettings.tooltips.deleteFile')}
                      className="px-2 py-0.5 text-2xs bg-red-500/20 text-red-400 hover:bg-red-500/30 rounded transition-colors disabled:opacity-50"
                    >
                      {t('embeddingSettings.actions.delete')}
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>

          {/* 범례 */}
          <div className="flex items-center gap-4 pt-2 border-t text-2xs text-ide-muted">
            <span className="flex items-center gap-1">
              <span className="w-2 h-2 rounded-full bg-green-400" />
              {t('embeddingSettings.status.done')}
            </span>
            <span className="flex items-center gap-1">
              <span className="w-2 h-2 rounded-full bg-yellow-400" />
              {t('embeddingSettings.status.waiting')}
            </span>
            <span className="flex items-center gap-1">
              <span className="w-2 h-2 rounded-full bg-red-400" />
              {t('embeddingSettings.status.failed')}
            </span>
            <span className="flex items-center gap-1">
              <span className="w-2 h-2 rounded-full bg-gray-500" />
              {t('embeddingSettings.status.inactive')}
            </span>
          </div>
        </div>
      </section>

      {/* 섹션: 자동 인덱싱 */}
      <section>
        <h3 className="text-sm font-medium text-ide-text flex items-center gap-2 mb-4">
          <Brain size={16} className="text-ide-accent" />
          {t('embeddingSettings.autoIndex.title')}</h3>

        <div className="p-4 rounded-xl border border-ide-border/50 space-y-3">
          {isAutoIndexLoading ? (
            <div className="flex items-center justify-center py-4">
              <Loader2 size={18} className="animate-spin text-ide-accent" />
            </div>
          ) : autoIndexLoadFailed || !autoIndex ? (
            <div className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 flex items-center justify-between gap-3">
              <span className="text-xs text-red-300">{t('embeddingSettings.autoIndex.loadFailed')}</span>
              <button
                onClick={() => void loadAutoIndex()}
                className="px-2 py-1 text-2xs rounded bg-red-500/20 text-red-200 hover:bg-red-500/30"
              >
                {t('embeddingSettings.runtime.retry')}
              </button>
            </div>
          ) : (
            <>
              <div className="flex items-start justify-between gap-3">
                <div className="space-y-1">
                  <p className="text-xs text-ide-text">{t('embeddingSettings.autoIndex.description')}</p>
                  <p className="text-2xs text-ide-muted">{t('embeddingSettings.autoIndex.sweepNote')}</p>
                </div>
                <button
                  role="switch"
                  aria-checked={autoIndex.enabled}
                  aria-label={t('embeddingSettings.autoIndex.title')}
                  disabled={isAutoIndexSaving}
                  onClick={() => void handleToggleAutoIndex(!autoIndex.enabled)}
                  className={clsx(
                    'relative shrink-0 w-11 h-6 rounded-full border transition-colors disabled:opacity-50',
                    autoIndex.enabled
                      ? 'bg-green-500/30 border-green-500/50'
                      : 'bg-ide-panel border-ide-border'
                  )}
                >
                  <span
                    className={clsx(
                      'absolute top-0.5 w-5 h-5 rounded-full transition-all flex items-center justify-center',
                      autoIndex.enabled ? 'left-[22px] bg-green-400' : 'left-0.5 bg-ide-muted'
                    )}
                  >
                    {isAutoIndexSaving && <Loader2 size={10} className="animate-spin text-ide-bg" />}
                  </span>
                </button>
              </div>

              <div className="flex items-center gap-2 flex-wrap">
                <span className={clsx(
                  'px-2 py-0.5 rounded-full text-2xs border',
                  autoIndex.enabled
                    ? 'bg-green-500/10 text-green-300 border-green-500/30'
                    : 'bg-ide-panel text-ide-muted border-ide-border'
                )}>
                  {autoIndex.enabled
                    ? t('embeddingSettings.autoIndex.enabled')
                    : t('embeddingSettings.autoIndex.disabled')}
                </span>
                <span className="px-2 py-0.5 rounded-full text-2xs border border-ide-border text-ide-muted">
                  {autoIndex.source === 'processor_config'
                    ? t('embeddingSettings.autoIndex.sourceExplicit')
                    : t('embeddingSettings.autoIndex.sourceDefault')}
                </span>
              </div>

              <p className="text-2xs text-ide-muted">{t('embeddingSettings.autoIndex.nodeOptOut')}</p>
            </>
          )}
        </div>
      </section>

      {/* 섹션: RAG 스코프 3줄 (코퍼스/세션/레포) */}
      <section>
        <h3 className="text-sm font-medium text-ide-text flex items-center gap-2 mb-4">
          <Database size={16} className="text-ide-accent" />
          {t('embeddingSettings.scopes.title')}
        </h3>

        <div className="space-y-3">
          <p className="text-2xs text-ide-muted">{t('embeddingSettings.scopes.description')}</p>

          {isScopesLoading ? (
            <div className="flex items-center justify-center py-6">
              <Loader2 size={20} className="animate-spin text-ide-accent" />
            </div>
          ) : scopesLoadFailed || !ragScopes ? (
            <div className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 flex items-center justify-between gap-3">
              <span className="text-xs text-red-300">{t('embeddingSettings.scopes.loadFailed')}</span>
              <button
                onClick={() => void loadRagScopes()}
                className="px-2 py-1 text-2xs rounded bg-red-500/20 text-red-200 hover:bg-red-500/30"
              >
                {t('embeddingSettings.scopes.retry')}
              </button>
            </div>
          ) : (
            <>
              {ragScopes.scopes.map(scope => {
                // A bar needs a denominator. Only the repo scope has one (the
                // snapshot's file count), so only it gets a bar; inventing a
                // denominator for the others would draw a gauge that measures
                // nothing.
                const coverage = scope.source_count && scope.source_count > 0
                  ? Math.min(100, Math.round((scope.vector_count / scope.source_count) * 100))
                  : null
                return (
                  <div
                    key={scope.scope}
                    className="p-3 rounded-lg bg-ide-panel border border-ide-border space-y-2"
                  >
                    <div className="flex items-center justify-between gap-3">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="text-xs text-ide-text font-medium truncate">{scope.label}</span>
                        <span className="px-1.5 py-0.5 rounded text-2xs bg-ide-border/40 text-ide-muted shrink-0">
                          {t(`embeddingSettings.scopes.axis.${scope.axis}`)}
                        </span>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0 text-2xs">
                        {/* These were `<span>`s: they stated the switch and could not
                            change it. A switch the Owner cannot flip is a label, not a
                            control, so each is a button that writes and then shows the
                            server's own projection. */}
                        <button
                          type="button"
                          disabled={savingScope === scope.scope || scope.editable === false}
                          onClick={() => void handleScopeUpdate(scope.scope, { write_enabled: !scope.write_enabled })}
                          data-testid={`rag-scope-write-${scope.scope}`}
                          aria-pressed={scope.write_enabled}
                          title={scope.editable === false ? t('embeddingSettings.scopes.notEditable') : undefined}
                          className={clsx(
                            'px-1.5 py-0.5 rounded border transition-colors',
                            scope.write_enabled
                              ? 'text-ide-text border-ide-accent/50 bg-ide-accent/10'
                              : 'text-ide-muted border-ide-border bg-transparent line-through',
                            savingScope === scope.scope || scope.editable === false
                              ? 'opacity-50 cursor-not-allowed'
                              : 'hover:border-ide-accent/70'
                          )}
                        >
                          {t('embeddingSettings.scopes.write')}
                        </button>
                        <button
                          type="button"
                          disabled={savingScope === scope.scope || scope.editable === false}
                          onClick={() => void handleScopeUpdate(scope.scope, { search_enabled: !scope.search_enabled })}
                          data-testid={`rag-scope-search-${scope.scope}`}
                          aria-pressed={scope.search_enabled}
                          title={scope.editable === false ? t('embeddingSettings.scopes.notEditable') : undefined}
                          className={clsx(
                            'px-1.5 py-0.5 rounded border transition-colors',
                            scope.search_enabled
                              ? 'text-ide-text border-ide-accent/50 bg-ide-accent/10'
                              : 'text-ide-muted border-ide-border bg-transparent line-through',
                            savingScope === scope.scope || scope.editable === false
                              ? 'opacity-50 cursor-not-allowed'
                              : 'hover:border-ide-accent/70'
                          )}
                        >
                          {t('embeddingSettings.scopes.search')}
                        </button>
                      </div>
                    </div>

                    <div className="flex items-baseline gap-2">
                      <span
                        className="text-lg font-semibold text-ide-text tabular-nums"
                        data-testid={`rag-scope-count-${scope.scope}`}
                      >
                        {scope.vector_count.toLocaleString()}
                      </span>
                      <span className="text-2xs text-ide-muted">
                        {t('embeddingSettings.scopes.vectors')} · {scope.unit}
                      </span>
                    </div>

                    {coverage !== null && (
                      <div className="space-y-1">
                        <div className="h-1 rounded-full bg-ide-border/60 overflow-hidden">
                          <div
                            className={clsx('h-full rounded-full', coverage > 0 ? 'bg-ide-accent' : 'bg-transparent')}
                            style={{ width: `${coverage}%` }}
                          />
                        </div>
                        <div className="flex items-center justify-between gap-2 text-2xs text-ide-muted">
                          <span>
                            {t('embeddingSettings.scopes.source')} {scope.source_count?.toLocaleString()}
                          </span>
                          {scope.source_detail && <span className="truncate">{scope.source_detail}</span>}
                        </div>
                      </div>
                    )}

                    {scope.vector_count === 0 && (
                      <p className="text-2xs text-amber-300">{t('embeddingSettings.scopes.empty')}</p>
                    )}

                    {scope.editable === false && (
                      <p
                        className="text-2xs text-amber-300"
                        data-testid={`rag-scope-blocked-${scope.scope}`}
                      >
                        {t('embeddingSettings.scopes.notEditable')}
                      </p>
                    )}

                    <div className="flex items-center justify-between gap-2 pt-1 border-t border-ide-border/40 text-2xs">
                      <span className="text-ide-muted truncate" title={scope.collection}>
                        {t('embeddingSettings.scopes.collection')}: {scope.collection}
                      </span>
                      <span className={clsx('shrink-0', scope.ready ? 'text-green-400' : 'text-amber-400')}>
                        {scope.ready
                          ? t('embeddingSettings.scopes.ready')
                          : t('embeddingSettings.scopes.notReady')}
                      </span>
                    </div>
                    {scope.readiness_reason && (
                      <p className="text-2xs text-ide-muted">{scope.readiness_reason}</p>
                    )}

                    {/* The identity this scope resolves to, stated per row. A scope can
                        pin its own model, so one process-wide line would describe the
                        wrong scope as soon as any row overrides it. */}
                    <div className="flex items-center justify-between gap-2 text-2xs">
                      <span className="text-ide-muted truncate">
                        {t('embeddingSettings.labels.model')}:{' '}
                        <span className="text-ide-text">
                          {scope.effective_model || t('embeddingSettings.scopes.inherited')}
                        </span>
                      </span>
                      <button
                        type="button"
                        onClick={() => openScopeDetails(scope)}
                        data-testid={`rag-scope-details-${scope.scope}`}
                        aria-expanded={expandedScope === scope.scope}
                        className="shrink-0 flex items-center gap-1 px-1.5 py-0.5 rounded border border-ide-border text-ide-muted hover:border-ide-accent/70 hover:text-ide-text transition-colors"
                      >
                        {t('embeddingSettings.labels.advancedSettings')}
                        <ChevronDown
                          size={10}
                          className={clsx('transition-transform', expandedScope === scope.scope && 'rotate-180')}
                        />
                      </button>
                    </div>

                    {expandedScope === scope.scope && (
                      <div className="p-2 rounded-lg border border-ide-border/60 bg-ide-bg/40 space-y-2">
                        {scope.identity_overridden ? (
                          <p className="text-2xs text-amber-300">
                            {t('embeddingSettings.scopes.identityOverridden')}
                          </p>
                        ) : (
                          <p className="text-2xs text-ide-muted">
                            {t('embeddingSettings.scopes.identityInherited')}
                          </p>
                        )}
                        <div className="grid grid-cols-3 gap-2">
                          {(['provider', 'model', 'dimension'] as const).map(field => (
                            <label key={field} className="space-y-1">
                              <span className="block text-2xs text-ide-muted">
                                {field === 'dimension'
                                  ? t('embeddingSettings.labels.dimensions')
                                  : t(`embeddingSettings.labels.${field}`)}
                              </span>
                              <input
                                value={scopeDrafts[scope.scope]?.[field] ?? ''}
                                onChange={event =>
                                  setScopeDrafts(current => ({
                                    ...current,
                                    [scope.scope]: {
                                      ...(current[scope.scope] ?? { provider: '', model: '', dimension: '' }),
                                      [field]: event.target.value,
                                    },
                                  }))
                                }
                                data-testid={`rag-scope-${field}-${scope.scope}`}
                                className="w-full px-1.5 py-1 rounded bg-ide-panel border border-ide-border text-2xs text-ide-text focus:border-ide-accent outline-none"
                              />
                            </label>
                          ))}
                        </div>
                        <div className="flex items-center justify-end gap-2">
                          {scope.identity_overridden && (
                            <button
                              type="button"
                              disabled={savingScope === scope.scope}
                              onClick={() => void handleScopeUpdate(scope.scope, { clear_identity: true })}
                              data-testid={`rag-scope-clear-identity-${scope.scope}`}
                              className="px-2 py-1 rounded border border-ide-border text-2xs text-ide-muted hover:text-ide-text"
                            >
                              {t('embeddingSettings.scopes.clearIdentity')}
                            </button>
                          )}
                          <button
                            type="button"
                            disabled={savingScope === scope.scope}
                            onClick={() => applyScopeIdentity(scope)}
                            data-testid={`rag-scope-save-identity-${scope.scope}`}
                            className="px-2 py-1 rounded bg-ide-accent/20 border border-ide-accent/50 text-2xs text-ide-text hover:bg-ide-accent/30"
                          >
                            {savingScope === scope.scope
                              ? t('embeddingSettings.scopes.saving')
                              : t('embeddingSettings.scopes.saveIdentity')}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                )
              })}

              {/* The inherited process-wide identity. Each row above states the
                  identity it actually resolves to, so this block is the baseline
                  those rows fall back to — not the only resolution. */}
              <div className="p-3 rounded-lg border border-ide-border/50 space-y-1 text-2xs text-ide-muted">
                <div className="flex items-center justify-between gap-2">
                  <span>{t('embeddingSettings.labels.provider')}</span>
                  <span className="text-ide-text">{ragScopes.provider}</span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span>{t('embeddingSettings.labels.model')}</span>
                  <span className="text-ide-text truncate" title={ragScopes.model}>{ragScopes.model}</span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span>{t('embeddingSettings.labels.dimensions')}</span>
                  <span className="text-ide-text">{ragScopes.dimensions ?? '?'}</span>
                </div>
              </div>
            </>
          )}
        </div>
      </section>

      {/* 섹션: 임베딩 Settings */}
      <section>
        <h3 className="text-sm font-medium text-ide-text flex items-center gap-2 mb-4">
          <Settings size={16} className="text-ide-accent" />
          {t('embeddingSettings.titles.settings')}</h3>

        <div className="space-y-4 p-4 rounded-xl border border-ide-border/50">
          <div className="flex items-center justify-between gap-3">
            <span className="text-2xs text-ide-muted">
              {t('embeddingSettings.runtime.processScope')}
            </span>
            <span className="px-2 py-1 rounded-full bg-blue-500/10 text-blue-300 border border-blue-500/30 text-2xs">
              {t('embeddingSettings.runtime.readOnly')}
            </span>
          </div>

          {isRuntimeLoading ? (
            <div className="flex items-center justify-center py-6">
              <Loader2 size={20} className="animate-spin text-ide-accent" />
            </div>
          ) : runtimeLoadFailed || !embeddingRuntime ? (
            <div className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 flex items-center justify-between gap-3">
              <span className="text-xs text-red-300">{t('embeddingSettings.runtime.loadFailed')}</span>
              <button
                onClick={() => void loadEmbeddingRuntime()}
                className="px-2 py-1 text-2xs rounded bg-red-500/20 text-red-200 hover:bg-red-500/30"
              >
                {t('embeddingSettings.runtime.retry')}
              </button>
            </div>
          ) : (
            <>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                <div className="p-3 rounded-lg bg-ide-panel border border-ide-border">
                  <div className="text-2xs text-ide-muted mb-1">{t('embeddingSettings.labels.provider')}</div>
                  <div className="text-sm text-ide-text font-medium">
                    {effectiveProvider?.display_name || embeddingRuntime.provider}
                  </div>
                  <div className="text-2xs text-ide-muted mt-1">{embeddingRuntime.provider}</div>
                </div>
                <div className="p-3 rounded-lg bg-ide-panel border border-ide-border">
                  <div className="text-2xs text-ide-muted mb-1">{t('embeddingSettings.labels.model')}</div>
                  <div className="text-sm text-ide-text font-medium">{embeddingRuntime.model}</div>
                  <div className="text-2xs text-ide-muted mt-1">
                    {t('embeddingSettings.labels.dimensions')} {embeddingRuntime.dimensions || '?'}
                  </div>
                </div>
              </div>

              <div className={clsx(
                'p-3 rounded-lg border flex items-start gap-2',
                embeddingRuntime.ready
                  ? 'bg-green-500/10 border-green-500/30'
                  : 'bg-amber-500/10 border-amber-500/30'
              )}>
                {embeddingRuntime.ready ? (
                  <CheckCircle size={14} className="text-green-400 shrink-0 mt-0.5" />
                ) : (
                  <AlertCircle size={14} className="text-amber-400 shrink-0 mt-0.5" />
                )}
                <div>
                  <p className={clsx('text-xs', embeddingRuntime.ready ? 'text-green-300' : 'text-amber-300')}>
                    {embeddingRuntime.ready
                      ? t('embeddingSettings.runtime.ready')
                      : t('embeddingSettings.runtime.notReady')}
                  </p>
                  {embeddingRuntime.readiness_reason && (
                    <p className="text-2xs text-ide-muted mt-1">{embeddingRuntime.readiness_reason}</p>
                  )}
                </div>
              </div>

              <div className="p-3 bg-blue-500/10 border border-blue-500/30 rounded-lg flex items-start gap-2">
                <Info size={14} className="text-blue-400 shrink-0 mt-0.5" />
                <div className="space-y-1">
                  <p className="text-2xs text-blue-300">
                    {embeddingRuntime.effective_source === 'initialized_vector_service'
                      ? t('embeddingSettings.runtime.sourceInitialized')
                      : t('embeddingSettings.runtime.sourceConfig')}
                  </p>
                  <p className="text-2xs text-blue-300">{t('embeddingSettings.runtime.migrationBoundary')}</p>
                </div>
              </div>

              <button
                onClick={() => setShowAdvanced(!showAdvanced)}
                className="flex items-center gap-2 text-xs text-ide-muted hover:text-ide-text transition-colors"
                aria-expanded={showAdvanced}
              >
                <ChevronDown
                  size={14}
                  className={clsx('transition-transform', showAdvanced && 'rotate-180')}
                />
                {t('embeddingSettings.runtime.registeredProviders')}
              </button>

              {showAdvanced && (
                <div className="space-y-2 pt-2 border-t border-ide-border/60">
                  {embeddingRuntime.providers.map(candidate => (
                    <div
                      key={candidate.id}
                      className={clsx(
                        'p-3 rounded-lg border',
                        candidate.id === embeddingRuntime.provider
                          ? 'border-ide-accent/60 bg-ide-accent/5'
                          : 'border-ide-border bg-ide-panel'
                      )}
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div>
                          <div className="text-xs text-ide-text font-medium">{candidate.display_name}</div>
                          <div className="text-2xs text-ide-muted">{candidate.id}</div>
                        </div>
                        <span className={clsx('text-2xs', candidate.ready ? 'text-green-400' : 'text-amber-400')}>
                          {candidate.ready
                            ? t('embeddingSettings.runtime.ready')
                            : t('embeddingSettings.runtime.notReady')}
                        </span>
                      </div>
                      <div className="mt-2 text-2xs text-ide-muted">
                        {candidate.models.length > 0
                          ? candidate.models.map(candidateModel => {
                              const dimensions = candidateModel.dimensions ? ` · ${candidateModel.dimensions}d` : ''
                              return `${candidateModel.id}${dimensions}`
                            }).join(', ')
                          : t('embeddingSettings.runtime.noModels')}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      </section>

      {/* 섹션: 재임베딩 */}
      <section>
        <h3 className="text-sm font-medium text-ide-text flex items-center gap-2 mb-4">
          <RefreshCw size={16} className="text-ide-accent" />
          {t('embeddingSettings.titles.dataManagement')}</h3>

        <div className="p-4 rounded-xl border border-ide-border/50 space-y-4">
          <div>
            <p className="text-xs text-ide-text mb-1">{t('embeddingSettings.data.reembedAllTitle')}</p>
            <p className="text-2xs text-ide-muted mb-3">
              {t('embeddingSettings.data.reembedAllDescription')}</p>
            <button
              onClick={handleReindex}
              disabled={isReindexing || !embedStats?.total}
              className={clsx(
                'flex items-center gap-2 px-4 py-2 text-xs rounded-lg transition-colors',
                isReindexing || !embedStats?.total
                  ? 'bg-ide-border text-ide-muted cursor-not-allowed'
                  : 'bg-orange-500/20 text-orange-300 hover:bg-orange-500/30 border border-orange-500/30'
              )}
            >
              {isReindexing ? (
                <>
                  <Loader2 size={14} className="animate-spin" />
                  {t('embeddingSettings.buttons.reembeddingInProgress')}</>
              ) : (
                <>
                  <RefreshCw size={14} />
                  {t('embeddingSettings.buttons.reembedAllWithCount', { count: embedStats?.total || 0 })}</>
              )}
            </button>
          </div>
        </div>
      </section>
    </div>
  )
}

export default EmbeddingSettingsPanel
