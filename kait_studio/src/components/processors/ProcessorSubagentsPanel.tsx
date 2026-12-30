import { useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { useTranslation, type TranslationKey } from '../../locales'
import { Bot, Loader2, RefreshCw } from 'lucide-react'

import apiClient from '../../api/client'
import type {
  AvailableAgentType,
  AvailableAgentTypeListResponse,
  ProcessorAgentProfileConfig,
} from '../../api/agents.contract'

interface ProcessorSubagentsPanelProps {
  processorId?: string
  projectRoot?: string | null
  onProfileChange?: (profile: ProcessorAgentProfileConfig) => void
}

function getAgentApprovalKey(agent: AvailableAgentType): string {
  return `${agent.source_kind}:${agent.name}`
}

type SubagentError = { message: string } | { key: TranslationKey }

function readApiError(error: unknown, fallback: TranslationKey): SubagentError {
  const candidate = error as { response?: { data?: { detail?: string } }; message?: string }
  const message = candidate.response?.data?.detail || candidate.message
  return message ? { message } : { key: fallback }
}

export default function ProcessorSubagentsPanel({
  processorId,
  projectRoot,
  onProfileChange,
}: ProcessorSubagentsPanelProps) {
  const { t } = useTranslation()
  const [catalog, setCatalog] = useState<AvailableAgentTypeListResponse | null>(null)
  const [profile, setProfile] = useState<ProcessorAgentProfileConfig>({
    enabled: false,
    allowed_fork_agents: [],
  })
  const [loading, setLoading] = useState(false)
  const [surfacePending, setSurfacePending] = useState(false)
  const [limitsPending, setLimitsPending] = useState(false)
  const [pendingAgentKey, setPendingAgentKey] = useState<string | null>(null)
  const [error, setError] = useState<SubagentError | null>(null)

  const load = useCallback(async () => {
    if (!processorId) {
      setCatalog(null)
      setProfile({ enabled: false, allowed_fork_agents: [] })
      return
    }

    setLoading(true)
    setError(null)
    try {
      const [nextCatalog, nextProfile] = await Promise.all([
        apiClient.listAvailableAgentTypes(processorId, projectRoot),
        apiClient.getProcessorAgentProfile(processorId),
      ])
      setCatalog(nextCatalog)
      setProfile(nextProfile.agents)
      onProfileChange?.(nextProfile.agents)
    } catch (loadError) {
      setError(readApiError(loadError, 'processorEditor.subagents.errors.load'))
    } finally {
      setLoading(false)
    }
  }, [onProfileChange, processorId, projectRoot])

  useEffect(() => {
    void load()
  }, [load])

  const approvedCount = useMemo(
    () => catalog?.agent_types.filter((agent) => agent.approved).length || 0,
    [catalog],
  )

  const applyProfile = useCallback((nextProfile: ProcessorAgentProfileConfig) => {
    setProfile(nextProfile)
    onProfileChange?.(nextProfile)
  }, [onProfileChange])

  const handleSurfaceToggle = useCallback(async () => {
    if (!processorId) return
    setSurfacePending(true)
    setError(null)
    try {
      const response = await apiClient.setProcessorAgentSurface(processorId, !profile.enabled)
      applyProfile(response.agents)
    } catch (toggleError) {
      setError(readApiError(toggleError, 'processorEditor.subagents.errors.surface'))
    } finally {
      setSurfacePending(false)
    }
  }, [applyProfile, processorId, profile.enabled])

  const handleLimitsChange = useCallback(async (patch: Partial<ProcessorAgentProfileConfig>) => {
    if (!processorId) return
    const nextProfile: ProcessorAgentProfileConfig = { ...profile, ...patch }
    setLimitsPending(true)
    setError(null)
    try {
      const response = await apiClient.replaceProcessorAgentProfile(processorId, nextProfile)
      applyProfile(response.agents)
    } catch (limitsError) {
      setError(readApiError(limitsError, 'processorEditor.subagents.errors.limits'))
    } finally {
      setLimitsPending(false)
    }
  }, [applyProfile, processorId, profile])

  const handleAgentToggle = useCallback(async (agent: AvailableAgentType) => {
    if (!processorId) return
    const approvalKey = getAgentApprovalKey(agent)
    setPendingAgentKey(approvalKey)
    setError(null)
    try {
      const response = await apiClient.setProcessorAgentBinding(
        approvalKey,
        processorId,
        !agent.approved,
      )
      applyProfile(response.agents)
      setCatalog((current) => current ? {
        ...current,
        approved: Math.max(current.approved + (agent.approved ? -1 : 1), 0),
        agent_types: current.agent_types.map((item) =>
          item.source_kind === agent.source_kind && item.name === agent.name
            ? { ...item, approved: !agent.approved }
            : item
        ),
      } : current)
    } catch (toggleError) {
      setError(readApiError(toggleError, 'processorEditor.subagents.errors.approval'))
    } finally {
      setPendingAgentKey(null)
    }
  }, [applyProfile, processorId])

  const rows = catalog?.agent_types || []
  const disabled = !processorId

  return (
    <section className="processor-tonal-section pt-6" aria-labelledby="processor-subagents-heading">
      <div className="processor-tonal-section__header mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          <div className="processor-tonal-section__hero-icon grid h-10 w-10 shrink-0 place-items-center rounded-2xl border border-ide-border/55 text-ide-accent shadow-[inset_0_1px_0_rgba(255,255,255,0.035)]">
            <Bot size={21} />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h4 id="processor-subagents-heading" className="text-xs font-bold uppercase tracking-[0.14em] text-ide-text">
                {t('processorEditor.subagents.title')}
              </h4>
              <span className="rounded-full bg-ide-panel px-2 py-0.5 text-[10px] font-bold text-ide-muted ring-1">
                {t('processorEditor.subagents.approvedCount', { approved: approvedCount, total: catalog?.total || 0 })}
              </span>
            </div>
            <p className="mt-1 max-w-[430px] text-[11px] leading-relaxed text-ide-muted">
              {t('processorEditor.subagents.description')}
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => void load()}
          disabled={loading || disabled}
          className="inline-flex h-9 items-center gap-2 rounded-xl border border-ide-border/80 bg-ide-bg px-3 text-[11px] font-bold text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-wait disabled:opacity-60"
        >
          {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
          {t('processorEditor.skills.sync')}
        </button>
      </div>

      <div className="overflow-hidden rounded-2xl border border-ide-border/50 bg-ide-bg shadow-[inset_0_1px_0_rgba(255,255,255,0.035)]">
        <div className="flex items-center justify-between gap-3 border-b border-ide-border/45 px-3.5 py-3">
          <div className="min-w-0">
            <div className="text-xs font-semibold text-ide-text">{t('processorEditor.subagents.surface')}</div>
            <div className="mt-0.5 text-[11px] text-ide-muted">
              {t('processorEditor.subagents.disableHint')}
            </div>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={profile.enabled}
            aria-label={t('processorEditor.subagents.enableSurface')}
            disabled={disabled || surfacePending}
            onClick={() => void handleSurfaceToggle()}
            className={clsx(
              'inline-flex h-8 min-w-[72px] items-center justify-center gap-1.5 rounded-full border px-3 text-[11px] font-bold transition-colors disabled:cursor-wait disabled:opacity-55',
              profile.enabled
                ? 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]'
                : 'border-ide-border bg-ide-panel text-ide-muted',
            )}
          >
            {surfacePending && <Loader2 size={12} className="animate-spin" />}
            {profile.enabled ? t('processorEditor.skills.on') : t('processorEditor.skills.off')}
          </button>
        </div>

        <div className="grid grid-cols-2 gap-x-3 gap-y-2 border-b border-ide-border/45 px-3.5 py-3 sm:grid-cols-4">
          <label className="flex min-w-0 flex-col gap-1 text-[11px] text-ide-muted">
            <span className="font-semibold text-ide-text">{t('processorEditor.subagents.limits.maxDepth')}</span>
            <input
              type="number"
              min={1}
              max={10}
              aria-label={t('processorEditor.subagents.limits.maxDepth')}
              value={profile.max_depth ?? 3}
              disabled={disabled || limitsPending}
              onChange={(event) => {
                const value = Number(event.target.value)
                if (Number.isInteger(value) && value >= 1 && value <= 10) void handleLimitsChange({ max_depth: value })
              }}
              className="h-8 rounded-lg border border-ide-border/80 bg-ide-bg px-2 text-xs text-ide-text disabled:opacity-55"
            />
          </label>
          <label className="flex min-w-0 flex-col gap-1 text-[11px] text-ide-muted">
            <span className="font-semibold text-ide-text">{t('processorEditor.subagents.limits.maxConcurrent')}</span>
            <input
              type="number"
              min={1}
              max={100}
              aria-label={t('processorEditor.subagents.limits.maxConcurrent')}
              value={profile.max_concurrent_workers ?? 20}
              disabled={disabled || limitsPending}
              onChange={(event) => {
                const value = Number(event.target.value)
                if (Number.isInteger(value) && value >= 1 && value <= 100) void handleLimitsChange({ max_concurrent_workers: value })
              }}
              className="h-8 rounded-lg border border-ide-border/80 bg-ide-bg px-2 text-xs text-ide-text disabled:opacity-55"
            />
          </label>
          <button
            type="button"
            role="switch"
            aria-checked={Boolean(profile.allow_inline_definitions)}
            aria-label={t('processorEditor.subagents.limits.allowInline')}
            disabled={disabled || limitsPending}
            onClick={() => void handleLimitsChange({ allow_inline_definitions: !profile.allow_inline_definitions })}
            className={clsx(
              'mt-auto inline-flex h-8 items-center justify-center gap-1.5 rounded-full border px-3 text-[11px] font-bold transition-colors disabled:cursor-wait disabled:opacity-55',
              profile.allow_inline_definitions
                ? 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]'
                : 'border-ide-border bg-ide-panel text-ide-muted',
            )}
          >
            {t('processorEditor.subagents.limits.allowInline')}
          </button>
          <button
            type="button"
            role="switch"
            aria-checked={Boolean(profile.default_background)}
            aria-label={t('processorEditor.subagents.limits.defaultBackground')}
            disabled={disabled || limitsPending}
            onClick={() => void handleLimitsChange({ default_background: !profile.default_background })}
            className={clsx(
              'mt-auto inline-flex h-8 items-center justify-center gap-1.5 rounded-full border px-3 text-[11px] font-bold transition-colors disabled:cursor-wait disabled:opacity-55',
              profile.default_background
                ? 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]'
                : 'border-ide-border bg-ide-panel text-ide-muted',
            )}
          >
            {t('processorEditor.subagents.limits.defaultBackground')}
          </button>
        </div>

        {!processorId && (
          <div className="m-3 rounded-xl border border-ide-border/70 px-3 py-2 text-[11px] leading-relaxed text-ide-muted">
            {t('processorEditor.subagents.saveFirst')}
          </div>
        )}

        {error && (
          <div className="m-3 rounded-xl border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-3 py-2 text-[11px] text-[var(--status-danger-text)]">
            {'key' in error ? t(error.key) : error.message}
          </div>
        )}

        {loading && rows.length === 0 ? (
          <div className="flex min-h-[120px] items-center justify-center gap-2 text-xs text-ide-muted">
            <Loader2 size={15} className="animate-spin" /> {t('processorEditor.subagents.loading')}
          </div>
        ) : rows.length === 0 ? (
          <div className="px-5 py-7 text-center">
            <div className="text-sm font-semibold text-ide-text">{t('processorEditor.subagents.emptyTitle')}</div>
            <p className="mx-auto mt-1 max-w-[360px] text-xs leading-relaxed text-ide-muted">
              {t('processorEditor.subagents.emptyHint')}
            </p>
          </div>
        ) : (
          <div className="max-h-[280px] divide-y divide-ide-border/40 overflow-y-auto custom-scrollbar">
            {rows.map((agent) => {
              const approvalKey = getAgentApprovalKey(agent)
              const pending = pendingAgentKey === approvalKey
              return (
                <article key={approvalKey} className={clsx('flex items-start gap-3 px-3.5 py-3', agent.approved && 'bg-ide-panel/45')}>
                  <div className="mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-ide-border/55 text-ide-muted">
                    <Bot size={17} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-semibold text-ide-text">{agent.name}</span>
                      <span className="rounded-full bg-ide-panel px-2 py-0.5 text-[10px] font-bold text-ide-muted ring-1">
                        {agent.source_kind}
                      </span>
                      {agent.model && (
                        <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">
                          {agent.model}
                        </span>
                      )}
                    </div>
                    <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-ide-muted">
                      {agent.description || t('aiExplorer.card.noDescription')}
                    </p>
                    {agent.tools.length > 0 && (
                      <div className="mt-1.5 truncate text-[10px] text-ide-muted">{t('processorEditor.subagents.tools', { tools: agent.tools.join(', ') })}</div>
                    )}
                    {agent.capabilities && (agent.capabilities.permission_mode || agent.capabilities.memory || agent.capabilities.isolation || agent.capabilities.effort || agent.capabilities.max_turns || (agent.capabilities.skills || []).length > 0 || (agent.capabilities.connectors || []).length > 0 || Object.keys(agent.capabilities.hooks || {}).length > 0) && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {agent.capabilities.permission_mode && (
                          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">{t('processorEditor.subagents.badges.permissionMode', { mode: agent.capabilities.permission_mode })}</span>
                        )}
                        {agent.capabilities.memory && (
                          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">{t('processorEditor.subagents.badges.memory', { scope: agent.capabilities.memory })}</span>
                        )}
                        {agent.capabilities.isolation && (
                          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">{t('processorEditor.subagents.badges.isolation', { mode: agent.capabilities.isolation })}</span>
                        )}
                        {agent.capabilities.effort && (
                          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">{t('processorEditor.subagents.badges.effort', { effort: agent.capabilities.effort })}</span>
                        )}
                        {agent.capabilities.max_turns && (
                          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">{t('processorEditor.subagents.badges.maxTurns', { turns: agent.capabilities.max_turns })}</span>
                        )}
                        {(agent.capabilities.skills || []).length > 0 && (
                          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">{t('processorEditor.subagents.badges.skills', { skills: (agent.capabilities.skills || []).join(', ') })}</span>
                        )}
                        {(agent.capabilities.connectors || []).length > 0 && (
                          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">{t('processorEditor.subagents.badges.connectors', { connectors: (agent.capabilities.connectors || []).map((scope) => scope.connector).join(', ') })}</span>
                        )}
                        {Object.keys(agent.capabilities.hooks || {}).length > 0 && (
                          <span className="rounded-full bg-ide-bg px-2 py-0.5 text-[10px] text-ide-muted ring-1">{t('processorEditor.subagents.badges.hooks', { events: Object.keys(agent.capabilities.hooks || {}).join(', ') })}</span>
                        )}
                      </div>
                    )}
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={agent.approved}
                    aria-label={t(agent.approved ? 'processorEditor.subagents.revokeNamed' : 'processorEditor.subagents.approveNamed', { name: agent.name })}
                    disabled={disabled || pending}
                    onClick={() => void handleAgentToggle(agent)}
                    className={clsx(
                      'inline-flex h-8 min-w-[82px] items-center justify-center gap-1.5 rounded-full border px-3 text-[11px] font-bold transition-colors disabled:cursor-wait disabled:opacity-55',
                      agent.approved
                        ? 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]'
                        : 'border-ide-border bg-ide-bg text-ide-muted hover:bg-ide-hover',
                    )}
                  >
                    {pending && <Loader2 size={12} className="animate-spin" />}
                    {agent.approved ? t('processorEditor.subagents.approved') : t('processorEditor.subagents.approve')}
                  </button>
                </article>
              )
            })}
          </div>
        )}

        {catalog && (catalog.conflicts.length > 0 || catalog.rejected_sources.length > 0) && (
          <div className="border-t border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] px-3.5 py-2 text-[10px] text-[var(--status-warning-text)]">
            {catalog.conflicts.length > 0 && t('processorEditor.subagents.conflicts', { names: catalog.conflicts.join(', ') }) + ' '}
            {catalog.rejected_sources.length > 0 && t('processorEditor.subagents.rejectedSources', { names: catalog.rejected_sources.join(', ') })}
          </div>
        )}
      </div>
    </section>
  )
}
