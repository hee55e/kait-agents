import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Bot, Check, Copy, KeyRound, Loader2, Plus, RefreshCw, Trash2 } from 'lucide-react'
import {
  dashboardApi,
  type DashboardAIInstance,
  type DashboardAIInstanceToken,
} from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

interface AIAccessTokensCardProps {
  aiInstances: DashboardAIInstance[]
  loadingAI: boolean
  onRefreshInventory: () => Promise<void> | void
}

function formatDate(value?: string | null): string {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleString()
}

function sortByUpdated(items: DashboardAIInstance[]): DashboardAIInstance[] {
  return [...items].sort((a, b) => {
    const left = new Date(a.updated_at || a.created_at || 0).getTime()
    const right = new Date(b.updated_at || b.created_at || 0).getTime()
    return right - left
  })
}

function sortByLatest(items: DashboardAIInstanceToken[]): DashboardAIInstanceToken[] {
  return [...items].sort((a, b) => {
    const left = new Date(a.created_at || 0).getTime()
    const right = new Date(b.created_at || 0).getTime()
    return right - left
  })
}

function getDefaultTokenForm(ai: DashboardAIInstance | null): { name: string; description: string } {
  if (!ai) {
    return { name: '', description: '' }
  }
  return {
    name: String(ai.name || '').trim(),
    description: String(ai.description || '').trim(),
  }
}

export default function AIAccessTokensCard({ aiInstances, loadingAI, onRefreshInventory }: AIAccessTokensCardProps) {
  const { t } = useTranslation()
  const [selectedAiId, setSelectedAiId] = useState<string | null>(null)
  const [tokens, setTokens] = useState<DashboardAIInstanceToken[]>([])
  const [loadingTokens, setLoadingTokens] = useState(false)
  const [creating, setCreating] = useState(false)
  const [revokingTokenId, setRevokingTokenId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [freshToken, setFreshToken] = useState<string | null>(null)
  const [copiedFreshToken, setCopiedFreshToken] = useState(false)
  const [form, setForm] = useState({
    name: '',
    description: '',
  })
  const autoFilledAiIdRef = useRef<string | null>(null)

  const sortedInstances = useMemo(() => sortByUpdated(aiInstances), [aiInstances])
  const sortedTokens = useMemo(() => sortByLatest(tokens), [tokens])
  const selectedAI = useMemo(
    () => sortedInstances.find((item) => item.ai_instance_id === selectedAiId) ?? null,
    [sortedInstances, selectedAiId]
  )

  useEffect(() => {
    setSelectedAiId((prev) => {
      if (prev && sortedInstances.some((item) => item.ai_instance_id === prev)) return prev
      return sortedInstances[0]?.ai_instance_id || null
    })
  }, [sortedInstances])

  useEffect(() => {
    if (!selectedAI) return
    if (autoFilledAiIdRef.current === selectedAI.ai_instance_id) return
    setForm(getDefaultTokenForm(selectedAI))
    setFreshToken(null)
    setCopiedFreshToken(false)
    autoFilledAiIdRef.current = selectedAI.ai_instance_id
  }, [selectedAI])

  const loadTokens = useCallback(async () => {
    if (!selectedAiId) {
      setTokens([])
      return
    }

    try {
      setLoadingTokens(true)
      setError(null)
      const result = await dashboardApi.listAiInstanceTokens(selectedAiId)
      setTokens(result || [])
    } catch (err: any) {
      setError(err?.message || t('dashboard.aiAccessTokens.errors.loadFailed'))
      setTokens([])
    } finally {
      setLoadingTokens(false)
    }
  }, [selectedAiId, t])

  useEffect(() => {
    loadTokens()
  }, [loadTokens])

  const refreshAll = useCallback(async () => {
    await Promise.allSettled([Promise.resolve(onRefreshInventory()), loadTokens()])
  }, [loadTokens, onRefreshInventory])

  const handleCreateToken = async () => {
    if (!selectedAiId || !form.name.trim()) return

    try {
      setCreating(true)
      setError(null)
      const created = await dashboardApi.createAiInstanceToken(selectedAiId, {
        name: form.name.trim(),
        description: form.description.trim() || undefined,
      })
      setFreshToken(created.token)
      setCopiedFreshToken(false)
      setForm(getDefaultTokenForm(selectedAI))
      await loadTokens()
    } catch (err: any) {
      setError(err?.message || t('dashboard.aiAccessTokens.errors.createFailed'))
    } finally {
      setCreating(false)
    }
  }

  const handleRevokeToken = async (token: DashboardAIInstanceToken) => {
    if (!selectedAiId) return
    if (!window.confirm(t('dashboard.aiAccessTokens.confirmRevoke', { name: token.name }))) return

    try {
      setRevokingTokenId(token.token_id)
      setError(null)
      await dashboardApi.deleteAiInstanceToken(selectedAiId, token.token_id)
      await loadTokens()
    } catch (err: any) {
      setError(err?.message || t('dashboard.aiAccessTokens.errors.revokeFailed'))
    } finally {
      setRevokingTokenId(null)
    }
  }

  const handleCopyFreshToken = async () => {
    if (!freshToken) return
    try {
      await navigator.clipboard.writeText(freshToken)
      setCopiedFreshToken(true)
      window.setTimeout(() => setCopiedFreshToken(false), 1200)
    } catch {
      setCopiedFreshToken(false)
    }
  }

  return (
    <section className="dashboard-feature-card">
      <header className="mb-4 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <KeyRound size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.aiAccessTokens.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.aiAccessTokens.refreshTitle')}
          onClick={refreshAll}
          disabled={loadingAI || loadingTokens}
        >
          {loadingAI || loadingTokens ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
        </button>
      </header>

      <div className="mb-3 rounded-lg border border-ide-border px-3 py-2">
        <p className="text-xs text-ide-muted">
          {t('dashboard.aiAccessTokens.description')}
        </p>
      </div>

      {sortedInstances.length === 0 && !loadingAI ? (
        <div className="rounded-xl border border-dashed border-ide-border px-4 py-6 text-center">
          <p className="text-sm text-ide-text">{t('dashboard.aiAccessTokens.empty.noInstancesTitle')}</p>
          <p className="mt-1 text-xs text-ide-muted">{t('dashboard.aiAccessTokens.empty.noInstancesDescription')}</p>
        </div>
      ) : (
        <div className="grid gap-4 xl:grid-cols-[280px_minmax(0,1fr)]">
          <aside className="space-y-2 rounded-xl border border-ide-border p-2">
            {sortedInstances.map((item) => {
              const selected = item.ai_instance_id === selectedAiId
              return (
                <button
                  key={item.ai_instance_id}
                  type="button"
                  onClick={() => setSelectedAiId(item.ai_instance_id)}
                  className={`w-full rounded-lg border px-3 py-2 text-left transition-colors ${
                    selected
                      ? 'border-ide-accent/60 bg-ide-accent/10'
                      : 'border-ide-border bg-ide-bg hover:border-ide-border-strong'
                  }`}
                >
                  <p className="truncate text-sm font-medium text-ide-text">{item.name}</p>
                  <p className="truncate text-[11px] text-ide-muted">
                    {item.category || t('dashboard.aiAccessTokens.uncategorized')}
                  </p>
                </button>
              )
            })}
          </aside>

          <div className="min-w-0">
            {selectedAI ? (
              <>
                <div className="mb-3 rounded-xl border border-ide-border p-3">
                  <div className="flex items-center gap-2">
                    <Bot size={14} className="text-ide-accent" />
                    <p className="text-sm font-semibold text-ide-text">{selectedAI.name}</p>
                  </div>
                  <p className="mt-1 text-xs text-ide-muted">
                    {t('dashboard.aiAccessTokens.aiIdLabel')} <span className="font-mono">{selectedAI.ai_instance_id}</span>
                  </p>
                </div>

                <div className="grid gap-2 md:grid-cols-[1fr_1fr_auto]">
                  <label className="block">
                    <span className="mb-1 block text-xs text-ide-muted">{t('dashboard.aiAccessTokens.form.tokenNameLabel')}</span>
                    <input
                      type="text"
                      value={form.name}
                      onChange={(event) => setForm((prev) => ({ ...prev, name: event.target.value }))}
                      placeholder={t('dashboard.aiAccessTokens.form.tokenNamePlaceholder')}
                      className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
                    />
                  </label>
                  <label className="block">
                    <span className="mb-1 block text-xs text-ide-muted">{t('dashboard.aiAccessTokens.form.descriptionLabel')}</span>
                    <input
                      type="text"
                      value={form.description}
                      onChange={(event) => setForm((prev) => ({ ...prev, description: event.target.value }))}
                      placeholder={t('dashboard.aiAccessTokens.form.descriptionPlaceholder')}
                      className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
                    />
                  </label>
                  <div className="flex items-end">
                    <button type="button" className="btn-primary w-full whitespace-nowrap" onClick={handleCreateToken} disabled={creating || !selectedAiId}>
                      {creating ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
                      <span>{t('dashboard.aiAccessTokens.form.issueButton')}</span>
                    </button>
                  </div>
                </div>

                {freshToken && (
                  <div className="mt-3 rounded-lg border border-ide-border p-3">
                    <p className="mb-1 text-xs font-medium text-ide-text">{t('dashboard.aiAccessTokens.createdHelp')}</p>
                    <p className="break-all font-mono text-xs text-ide-accent">{freshToken}</p>
                    <div className="mt-2">
                      <button type="button" className="btn-icon" onClick={handleCopyFreshToken} title={t('dashboard.aiAccessTokens.copyCreatedToken')}>
                        {copiedFreshToken ? <Check size={14} /> : <Copy size={14} />}
                      </button>
                    </div>
                  </div>
                )}

                {error && <p className="mt-3 text-xs text-status-error">{error}</p>}

                <div className="mt-4 space-y-2">
                  {sortedTokens.map((token) => {
                    const isRevoking = revokingTokenId === token.token_id
                    return (
                      <article
                        key={token.token_id}
                        className="rounded-lg border border-ide-border px-3 py-2"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <p className="text-sm font-medium text-ide-text">{token.name}</p>
                            <p className="text-xs text-ide-muted">
                              {t('dashboard.aiAccessTokens.tokenMeta', {
                                prefix: token.token_prefix,
                                usageCount: token.usage_count,
                                lastUsedAt: formatDate(token.last_used_at),
                              })}
                            </p>
                            {token.description && (
                              <p className="mt-1 text-[11px] text-ide-muted">{token.description}</p>
                            )}
                          </div>
                          <button
                            type="button"
                            className="btn-icon btn-icon-danger"
                            title={t('dashboard.aiAccessTokens.revokeButtonTitle')}
                            onClick={() => handleRevokeToken(token)}
                            disabled={isRevoking}
                          >
                            {isRevoking ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
                          </button>
                        </div>
                        <p className="mt-1 text-[11px] text-ide-muted">
                          {t('dashboard.aiAccessTokens.createdAt', { createdAt: formatDate(token.created_at) })}
                        </p>
                      </article>
                    )
                  })}
                  {!loadingTokens && sortedTokens.length === 0 && (
                    <p className="text-xs text-ide-muted">{t('dashboard.aiAccessTokens.empty.noTokens')}</p>
                  )}
                </div>
              </>
            ) : (
              <p className="text-sm text-ide-muted">{t('dashboard.aiAccessTokens.empty.selectAi')}</p>
            )}
          </div>
        </div>
      )}
    </section>
  )
}
