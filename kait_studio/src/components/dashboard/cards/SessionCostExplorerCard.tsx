import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Coins, RefreshCw } from 'lucide-react'
import apiClient from '../../../api/client'
import type { Session, TokenLedgerHistoryResponse } from '../../../api/conversationCorpus.contract'
import type { AIInstance } from '../../../api/aiCore.contract'
import { useTranslation } from '../../../locales'
import {
  formatCompactNumber,
  formatTime,
  formatWholeNumber,
} from '../services/dashboardFormat'
import {
  aggregateLedgerByModel,
  capModelAggregates,
  readEntryBilling,
  readLedgerSource,
  readSessionBilling,
  summarizeLedgerWindow,
  type LedgerModelAggregate,
} from '../services/tokenLedgerContract'
import { UsageCostValue } from '../sections/usage/UsageCurrencyDisplay'
import type { UsageCurrencyState } from '../sections/usage/usageCurrency'

const LEDGER_FETCH_LIMIT = 1000
const MODEL_TABLE_MAX_ROWS = 8
const RECENT_ENTRY_ROWS = 12


function resolveAIInstanceId(instance: AIInstance): string | null {
  for (const candidate of [instance.ai_instance_id, instance.id]) {
    if (typeof candidate !== 'string') continue
    const normalized = candidate.trim()
    if (normalized) return normalized
  }
  return null
}

// Literal class maps — template-literal class names get purged by Tailwind's
// content scan (see timelineVisuals.tsx / TriggerPanel.tsx precedent).
const BADGE_ESTIMATED = 'kait-status-badge kait-status-badge--warning'
const BADGE_UNPRICED = 'kait-status-badge kait-status-badge--muted'
const BADGE_MISSING = 'kait-status-badge kait-status-badge--muted'
const BADGE_INFO = 'kait-status-badge kait-status-badge--info'

function sessionLabel(session: Session): string {
  const base =
    (typeof session.name === 'string' && session.name.trim()) ||
    (typeof session.preview === 'string' && session.preview.trim()) ||
    session.session_id.slice(0, 8)
  const truncated = base.length > 42 ? `${base.slice(0, 42)}…` : base
  const count = typeof session.message_count === 'number' ? ` (${session.message_count})` : ''
  return `${truncated}${count}`
}

interface ModelRowProps {
  aggregate: LedgerModelAggregate
  label: string
  /** Rate-card key when it differs from the invoked model (family-fallback pricing). */
  rateKeyLabel?: string | null
  estimatedLabel: string
  unpricedLabel: string
  missingLabel: string
  noCostLabel: string
  currency: UsageCurrencyState
}

function ModelRow({ aggregate, label, rateKeyLabel, estimatedLabel, unpricedLabel, missingLabel, noCostLabel, currency }: ModelRowProps) {
  return (
    <tr>
      <td className="dashboard-data-table__model">
        <span className="text-ide-text">{label}</span>
        {rateKeyLabel && <span className="dashboard-support-copy ml-1">{rateKeyLabel}</span>}
        <span className="dashboard-data-table__badges">
          {aggregate.estimatedEntries > 0 && <span className={BADGE_ESTIMATED}>{estimatedLabel}</span>}
          {aggregate.unpricedEntries > 0 && <span className={BADGE_UNPRICED}>{unpricedLabel}</span>}
          {aggregate.missingUsageEntries > 0 && <span className={BADGE_MISSING}>{missingLabel}</span>}
        </span>
      </td>
      <td>{formatWholeNumber(aggregate.entries)}</td>
      <td>{formatCompactNumber(aggregate.inputTokens)}</td>
      <td>{formatCompactNumber(aggregate.outputTokens)}</td>
      <td>{formatCompactNumber(aggregate.cachedTokens)}</td>
      <td>{formatCompactNumber(aggregate.reasoningTokens)}</td>
      <td className="dashboard-data-table__cost">
        <UsageCostValue valueUsd={aggregate.costUsd} currency={currency} fallback={noCostLabel} />
      </td>
    </tr>
  )
}

interface SessionCostExplorerCardProps {
  currency: UsageCurrencyState
}

export default function SessionCostExplorerCard({ currency }: SessionCostExplorerCardProps) {
  const { t } = useTranslation()
  const [instances, setInstances] = useState<AIInstance[]>([])
  const [instanceId, setInstanceId] = useState<string>('')
  const [sessions, setSessions] = useState<Session[]>([])
  const [sessionId, setSessionId] = useState<string>('')
  const [ledger, setLedger] = useState<TokenLedgerHistoryResponse | null>(null)
  const [loadingInstances, setLoadingInstances] = useState(false)
  const [loadingSessions, setLoadingSessions] = useState(false)
  const [loadingLedger, setLoadingLedger] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ledgerAbortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    let cancelled = false
    setLoadingInstances(true)
    apiClient
      .listAIInstances(0, 100)
      .then((items) => {
        if (cancelled) return
        setInstances(items)
      })
      .catch(() => {
        if (cancelled) return
        setError(t('dashboard.usage.ledger.loadError'))
      })
      .finally(() => {
        if (!cancelled) setLoadingInstances(false)
      })
    return () => {
      cancelled = true
    }
  }, [t])

  useEffect(() => {
    if (!instanceId) {
      setSessions([])
      setSessionId('')
      return
    }
    let cancelled = false
    setLoadingSessions(true)
    setError(null)
    apiClient
      .listSessions(instanceId, {
        limit: 50,
        includeDisplayMessageCounts: false,
        includeRuntimeSummary: false,
      })
      .then((items) => {
        if (cancelled) return
        setSessions(items)
        setSessionId('')
        setLedger(null)
      })
      .catch(() => {
        if (cancelled) return
        setError(t('dashboard.usage.ledger.loadError'))
      })
      .finally(() => {
        if (!cancelled) setLoadingSessions(false)
      })
    return () => {
      cancelled = true
    }
  }, [instanceId, t])

  const loadLedger = useCallback(
    (targetSessionId: string) => {
      if (!targetSessionId) {
        // Clearing the selection while a request is in flight used to leave
        // loadingLedger true forever: the aborted request's handlers all bail on
        // signal.aborted, including the finally, so nothing reset the flag and the
        // card was left spinning with neither data nor its empty-state hint.
        ledgerAbortRef.current?.abort()
        setLedger(null)
        setLoadingLedger(false)
        return
      }
      ledgerAbortRef.current?.abort()
      const controller = new AbortController()
      ledgerAbortRef.current = controller
      setLoadingLedger(true)
      setError(null)
      apiClient
        .getSessionTokenLedger(targetSessionId, LEDGER_FETCH_LIMIT, controller.signal)
        .then((response) => {
          if (controller.signal.aborted) return
          setLedger(response)
        })
        .catch(() => {
          if (controller.signal.aborted) return
          setError(t('dashboard.usage.ledger.loadError'))
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoadingLedger(false)
        })
    },
    [t]
  )

  useEffect(() => {
    loadLedger(sessionId)
    return () => {
      ledgerAbortRef.current?.abort()
    }
  }, [sessionId, loadLedger])

  const entries = useMemo(() => ledger?.entries ?? [], [ledger])
  const windowTotals = useMemo(() => summarizeLedgerWindow(entries), [entries])
  const sessionBilling = useMemo(() => readSessionBilling(ledger?.summary), [ledger])
  const ledgerSource = useMemo(() => readLedgerSource(ledger?.summary), [ledger])
  const modelAggregates = useMemo(() => aggregateLedgerByModel(entries), [entries])
  const { rows: modelRows, overflow: modelOverflow } = useMemo(
    () => capModelAggregates(modelAggregates, MODEL_TABLE_MAX_ROWS),
    [modelAggregates]
  )
  const recentEntries = useMemo(() => entries.slice(-RECENT_ENTRY_ROWS).reverse(), [entries])

  const truncatedWindow = entries.length >= LEDGER_FETCH_LIMIT
  const fallbackSource = ledgerSource === 'fallback_chat_messages'
  const busy = loadingInstances || loadingSessions || loadingLedger

  return (
    <section className="dashboard-feature-card dashboard-col-12">
      <div className="dashboard-usage-section__subheader">
        <div>
          <p className="dashboard-eyebrow">
            <Coins size={11} className="dashboard-kpi-icon" /> {t('dashboard.usage.ledger.title')}
          </p>
          <p className="dashboard-support-copy">{t('dashboard.usage.ledger.description')}</p>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.usage.refreshTitle')}
          onClick={() => loadLedger(sessionId)}
          disabled={busy || !sessionId}
        >
          <RefreshCw size={14} className={loadingLedger ? 'animate-spin' : ''} />
        </button>
      </div>

      <div className="dashboard-select-row mt-3">
        <label className="dashboard-select-field">
          <span className="dashboard-kpi-label">{t('dashboard.usage.ledger.aiInstance')}</span>
          <select
            value={instanceId}
            onChange={(event) => setInstanceId(event.target.value)}
            disabled={loadingInstances}
          >
            <option value="">{t('dashboard.usage.ledger.selectInstance')}</option>
            {instances.map((instance) => {
              const value = resolveAIInstanceId(instance)
              if (!value) return null
              return (
                <option key={value} value={value}>
                  {instance.name}
                </option>
              )
            })}
          </select>
        </label>
        <label className="dashboard-select-field">
          <span className="dashboard-kpi-label">{t('dashboard.usage.ledger.session')}</span>
          <select
            value={sessionId}
            onChange={(event) => setSessionId(event.target.value)}
            disabled={!instanceId || loadingSessions}
          >
            <option value="">{t('dashboard.usage.ledger.selectSession')}</option>
            {sessions.map((session) => (
              <option key={session.session_id} value={session.session_id}>
                {sessionLabel(session)}
              </option>
            ))}
          </select>
        </label>
      </div>

      {!ledger && !loadingLedger && (
        <p className="dashboard-support-copy mt-3">{t('dashboard.usage.ledger.empty')}</p>
      )}

      {ledger && (
        <>
          <div className="dashboard-usage-section__summary-grid mt-3">
            <article className="dashboard-kpi-tile">
              <div className="dashboard-kpi-head">
                <span className="dashboard-kpi-label">{t('dashboard.usage.ledger.kpi.entries')}</span>
              </div>
              <p className="dashboard-kpi-value">{formatWholeNumber(windowTotals.entries)}</p>
            </article>
            <article className="dashboard-kpi-tile">
              <div className="dashboard-kpi-head">
                <span className="dashboard-kpi-label">{t('dashboard.usage.ledger.kpi.windowInput')}</span>
              </div>
              <p className="dashboard-kpi-value">{formatCompactNumber(windowTotals.inputTokens)}</p>
            </article>
            <article className="dashboard-kpi-tile">
              <div className="dashboard-kpi-head">
                <span className="dashboard-kpi-label">{t('dashboard.usage.ledger.kpi.windowOutput')}</span>
              </div>
              <p className="dashboard-kpi-value">{formatCompactNumber(windowTotals.outputTokens)}</p>
            </article>
            <article className="dashboard-kpi-tile">
              <div className="dashboard-kpi-head">
                <span className="dashboard-kpi-label">{t('dashboard.usage.ledger.kpi.windowCached')}</span>
              </div>
              <p className="dashboard-kpi-value">{formatCompactNumber(windowTotals.cachedTokens)}</p>
            </article>
          </div>

          {(truncatedWindow || fallbackSource) && (
            <div className="dashboard-caveat-row mt-2">
              {truncatedWindow && (
                <span className={BADGE_INFO}>
                  {t('dashboard.usage.ledger.truncated', { limit: LEDGER_FETCH_LIMIT })}
                </span>
              )}
              {fallbackSource && (
                <span className={BADGE_UNPRICED}>{t('dashboard.usage.ledger.fallbackSource')}</span>
              )}
            </div>
          )}

          <div className="dashboard-cost-strip mt-3">
            <div>
              <p className="dashboard-kpi-label">{t('dashboard.usage.ledger.billing.title')}</p>
              <p className="dashboard-cost-strip__value">
                <UsageCostValue
                  valueUsd={sessionBilling?.costUsd}
                  currency={currency}
                  fallback={t('dashboard.usage.ledger.billing.noCost')}
                />
              </p>
            </div>
            <div className="dashboard-cost-strip__meta">
              {sessionBilling && (
                <>
                  <span className={BADGE_INFO}>
                    {t('dashboard.usage.ledger.billing.coverage', {
                      value: (sessionBilling.coveragePercent ?? 0).toFixed(1),
                    })}
                  </span>
                  <span className={BADGE_UNPRICED}>
                    {t('dashboard.usage.ledger.billing.unpriced', { count: sessionBilling.unpricedEntries })}
                  </span>
                  {sessionBilling.estimatedEntries > 0 && (
                    <span className={BADGE_ESTIMATED}>
                      {t('dashboard.usage.ledger.billing.estimated', { count: sessionBilling.estimatedEntries })}
                    </span>
                  )}
                  {sessionBilling.rateCardVersion && (
                    <span className={BADGE_UNPRICED}>
                      {t('dashboard.usage.ledger.billing.rateCardVersion', {
                        version: sessionBilling.rateCardVersion,
                      })}
                    </span>
                  )}
                </>
              )}
            </div>
          </div>
          <p className="dashboard-support-copy mt-2">{t('dashboard.usage.ledger.billing.caveat')}</p>

          <div className="dashboard-ledger-columns mt-3">
            <div>
              <p className="dashboard-kpi-label">{t('dashboard.usage.ledger.models.title')}</p>
              <div className="dashboard-table-wrap mt-2">
                <table className="dashboard-data-table">
                  <thead>
                    <tr>
                      <th>{t('dashboard.usage.ledger.table.model')}</th>
                      <th>{t('dashboard.usage.ledger.table.calls')}</th>
                      <th>{t('dashboard.usage.ledger.table.input')}</th>
                      <th>{t('dashboard.usage.ledger.table.output')}</th>
                      <th>{t('dashboard.usage.ledger.table.cached')}</th>
                      <th>{t('dashboard.usage.ledger.table.reasoning')}</th>
                      <th>{t('dashboard.usage.ledger.table.cost')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {modelRows.map((aggregate) => (
                      <ModelRow
                        key={aggregate.key}
                        aggregate={aggregate}
                        label={
                          aggregate.model ??
                          aggregate.modelKey ??
                          t('dashboard.usage.ledger.modelUnknown')
                        }
                        /* Family-fallback pricing stays visible without renaming the
                           model: show the rate-card key only when it differs. */
                        rateKeyLabel={
                          aggregate.modelKey && aggregate.modelKey !== aggregate.model
                            ? t('dashboard.usage.ledger.models.pricedAs', { key: aggregate.modelKey })
                            : null
                        }
                        estimatedLabel={t('dashboard.usage.ledger.badge.estimated')}
                        unpricedLabel={t('dashboard.usage.ledger.badge.unpriced')}
                        missingLabel={t('dashboard.usage.ledger.badge.missingUsage')}
                        noCostLabel={t('dashboard.usage.ledger.billing.noCost')}
                        currency={currency}
                      />
                    ))}
                    {modelOverflow && (
                      <ModelRow
                        aggregate={modelOverflow}
                        label={t('dashboard.usage.ledger.models.othersRow', {
                          count: modelAggregates.length - modelRows.length,
                        })}
                        estimatedLabel={t('dashboard.usage.ledger.badge.estimated')}
                        unpricedLabel={t('dashboard.usage.ledger.badge.unpriced')}
                        missingLabel={t('dashboard.usage.ledger.badge.missingUsage')}
                        noCostLabel={t('dashboard.usage.ledger.billing.noCost')}
                        currency={currency}
                      />
                    )}
                  </tbody>
                </table>
              </div>
              <p className="dashboard-support-copy mt-2">{t('dashboard.usage.ledger.models.caveat')}</p>
              <p className="dashboard-support-copy mt-1">
                <span className={BADGE_UNPRICED}>{t('dashboard.usage.ledger.models.aggregateMock')}</span>
              </p>
            </div>

            <div>
              <p className="dashboard-kpi-label">{t('dashboard.usage.ledger.entries.title')}</p>
              <div className="dashboard-table-wrap mt-2">
                <table className="dashboard-data-table">
                  <thead>
                    <tr>
                      <th>{t('dashboard.usage.ledger.table.time')}</th>
                      <th>{t('dashboard.usage.ledger.table.turn')}</th>
                      <th>{t('dashboard.usage.ledger.table.model')}</th>
                      <th>{t('dashboard.usage.ledger.table.input')}</th>
                      <th>{t('dashboard.usage.ledger.table.output')}</th>
                      <th>{t('dashboard.usage.ledger.table.cached')}</th>
                      <th>{t('dashboard.usage.ledger.table.cost')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {recentEntries.map((entry, index) => {
                      const billing = readEntryBilling(entry)
                      const rowKey =
                        (typeof entry.ledger_id === 'string' && entry.ledger_id) ||
                        (typeof entry.message_id === 'string' && entry.message_id) ||
                        `row-${index}`
                      return (
                        <tr key={rowKey}>
                          <td>{formatTime(typeof entry.created_at === 'string' ? entry.created_at : null)}</td>
                          {/* turn_index is a (message_order // 2) + 1 heuristic over
                              persisted fragments, not a conversation turn — a 3-turn
                              session yields 1 / 106 / 146. Rendered as the ledger
                              ordinal it is, under a matching header. */}
                          <td>{typeof entry.turn_index === 'number' ? entry.turn_index : '-'}</td>
                          <td className="dashboard-data-table__model">
                            <span className="text-ide-text">
                              {billing.model ?? t('dashboard.usage.ledger.modelUnknown')}
                            </span>
                          </td>
                          <td>{formatCompactNumber(typeof entry.input_tokens === 'number' ? entry.input_tokens : 0)}</td>
                          <td>{formatCompactNumber(typeof entry.output_tokens === 'number' ? entry.output_tokens : 0)}</td>
                          <td>{formatCompactNumber(typeof entry.cached_tokens === 'number' ? entry.cached_tokens : 0)}</td>
                          <td className="dashboard-data-table__cost">
                            <UsageCostValue
                              valueUsd={billing.costUsd}
                              currency={currency}
                              fallback={t('dashboard.usage.ledger.billing.noCost')}
                            />
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
                <p className="dashboard-support-copy mt-2">
                  {t('dashboard.usage.ledger.table.turnCaveat')}
                </p>
              </div>
            </div>
          </div>
        </>
      )}

      {error && <p className="dashboard-support-copy mt-3 text-status-warning">{error}</p>}
    </section>
  )
}
