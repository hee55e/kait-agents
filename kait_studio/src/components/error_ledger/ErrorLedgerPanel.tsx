import clsx from 'clsx'
import { CircleAlert, Loader2, RefreshCw, ShieldAlert, X } from 'lucide-react'

import type { ErrorLedgerSourceIntegrity } from '../../api/errorLedger.contract'
import { useTranslation, type Locale, type UseTranslationReturn } from '../../locales'
import ErrorLedgerRow from './ErrorLedgerRow'
import { useErrorLedger } from './useErrorLedger'
import './errorLedgerPanel.css'

interface ErrorLedgerPanelProps {
  onClose?: () => void
}

type SourceIntegrityNotice = {
  title: string
  detail: string
}

function sourceIntegrityNotice(integrity: ErrorLedgerSourceIntegrity | undefined, t: UseTranslationReturn['t'], locale: Locale): SourceIntegrityNotice | null {
  const formatCount = (count: number): string => count.toLocaleString(locale)
  if (integrity?.status === 'readable') return null

  if (!integrity) {
    return {
      title: t('errorLedger.integrity.unknown'),
      detail: t('errorLedger.integrity.unknownDetail'),
    }
  }

  if (integrity.status === 'no_data') {
    const unavailable = integrity.files_unavailable > 0
      ? ` · ${t('errorLedger.integrity.unavailableFiles', { count: formatCount(integrity.files_unavailable) })}`
      : ''
    return {
      title: t('errorLedger.integrity.noData'),
      detail: t('errorLedger.integrity.noDataDetail', { unavailable }),
    }
  }

  const issues = [
    t('errorLedger.integrity.filesRead', { count: formatCount(integrity.files_read) }),
    integrity.files_unavailable > 0
      ? t('errorLedger.integrity.unavailableFiles', { count: formatCount(integrity.files_unavailable) })
      : null,
    t('errorLedger.integrity.recordsRead', { lines: formatCount(integrity.lines_read), records: formatCount(integrity.records_read) }),
    integrity.source_changed > 0 ? t('errorLedger.integrity.sourceChanged', { count: formatCount(integrity.source_changed) }) : null,
    integrity.capped_markers > 0 ? t('errorLedger.integrity.capped', { count: formatCount(integrity.capped_markers) }) : null,
    (integrity.writer_loss_markers ?? 0) > 0 ? t('errorLedger.integrity.writerLoss', { count: formatCount(integrity.writer_loss_markers ?? 0) }) : null,
  ].filter((item): item is string => item !== null)

  return {
    title: t('errorLedger.integrity.incomplete'),
    detail: issues.length > 0
      ? t('errorLedger.integrity.incompleteDetail', { issues: issues.join(' · ') })
      : t('errorLedger.integrity.incompleteFallback'),
  }
}

/**
 * The owner's error ledger.
 *
 * Default view is deliberately narrow: a blocking failure or a failed fix, and
 * nothing else. The noise floor is real -- the backend suppresses ~96% of the
 * WARNING tier before this panel ever sees it -- so the scan strip reports the
 * suppressed counts instead of hiding them, and the filter toggle exposes the
 * rest of the tiers on demand.
 */
function ErrorLedgerPanel({ onClose }: ErrorLedgerPanelProps) {
  const { t, locale } = useTranslation()
  const model = useErrorLedger()
  const { ledger } = model

  const integrityNotice = sourceIntegrityNotice(ledger?.source_integrity, t, locale)

  return (
    <div className="error-ledger-panel">
      <header className="error-ledger-panel__header">
        <div className="error-ledger-panel__title">
          <ShieldAlert size={16} />
          <h2>{t('errorLedger.title')}</h2>
        </div>
        <button
          type="button"
          className="error-ledger-panel__icon-button"
          onClick={model.refresh}
          disabled={model.loading}
          aria-label={t('errorLedger.actions.refresh')}
          title={t('errorLedger.actions.refresh')}
        >
          <RefreshCw size={14} className={model.loading ? 'error-ledger-spin' : undefined} />
        </button>
        {onClose ? (
          <button
            type="button"
            className="error-ledger-panel__icon-button"
            onClick={onClose}
            aria-label={t('common.close')}
          >
            <X size={14} />
          </button>
        ) : null}
      </header>

      <p className="error-ledger-panel__subtitle">{t('errorLedger.subtitle')}</p>

      <div className="error-ledger-toolbar">
        <button
          type="button"
          className={clsx('error-ledger-toggle', model.signalOnly && 'is-active')}
          onClick={() => model.setSignalOnly(!model.signalOnly)}
          aria-pressed={model.signalOnly}
        >
          {t('errorLedger.filters.signalOnly')}
        </button>
        <button
          type="button"
          className={clsx('error-ledger-toggle', model.includeWarningTier && 'is-active')}
          onClick={() => model.setIncludeWarningTier(!model.includeWarningTier)}
          aria-pressed={model.includeWarningTier}
        >
          {t('errorLedger.filters.includeWarning')}
        </button>
        {model.signalOnly && model.hiddenGroupCount > 0 ? (
          <span className="error-ledger-toolbar__hint">
            {t('errorLedger.filters.hidden', { count: model.hiddenGroupCount })}
          </span>
        ) : null}
      </div>

      {ledger ? (
        <div className="error-ledger-scan" aria-live="polite">
          <span>{t('errorLedger.scan.groups', { count: ledger.group_count })}</span>
          <span>{t('errorLedger.scan.incidents', { count: ledger.incident_count })}</span>
          <span>{t('errorLedger.scan.scanned', { count: ledger.scanned_count.toLocaleString() })}</span>
          {/* Suppressed rows are counted, never silently dropped. */}
          <span title={ledger.suppression_breakdown.map((item) => `${item.pattern}: ${item.count}`).join('\n')}>
            {t('errorLedger.scan.suppressed', { count: ledger.suppressed_count.toLocaleString() })}
          </span>
          {ledger.truncated ? <span>{t('errorLedger.scan.truncated')}</span> : null}
        </div>
      ) : null}

      {ledger && integrityNotice ? (
        <div className="error-ledger-source-integrity" role="status">
          <CircleAlert size={13} />
          <div>
            <p>{integrityNotice.title}</p>
            <span>{integrityNotice.detail}</span>
          </div>
        </div>
      ) : null}

      <div className="error-ledger-panel__content">
        {model.error ? (
          <p className="error-ledger-inline-status error-ledger-inline-status--error">
            <CircleAlert size={12} />
            {model.error}
          </p>
        ) : null}

        {model.loading && !ledger ? (
          <p className="error-ledger-inline-status">
            <Loader2 size={12} className="error-ledger-spin" />
            {t('errorLedger.loading')}
          </p>
        ) : null}

        {!model.loading && !model.error && model.visibleGroups.length === 0 ? (
          <div className="error-ledger-empty">
            <ShieldAlert size={26} />
            <p>{integrityNotice ? t('errorLedger.integrity.emptyUnknown') : t('errorLedger.empty.title')}</p>
            <p className="error-ledger-empty__hint">
              {integrityNotice ? t('errorLedger.integrity.checkStatus') : t('errorLedger.empty.hint')}
            </p>
          </div>
        ) : null}

        <ul className="error-ledger-list">
          {model.visibleGroups.map((group) => (
            <ErrorLedgerRow
              key={group.fingerprint}
              group={group}
              expanded={model.expandedFingerprint === group.fingerprint}
              detail={model.detailOf(group.fingerprint)}
              detailLoading={model.detailLoading}
              detailError={model.expandedFingerprint === group.fingerprint ? model.detailError : null}
              ackPending={model.ackPending}
              ackError={model.expandedFingerprint === group.fingerprint ? model.ackError : null}
              onToggle={model.toggleExpanded}
              onAcknowledge={model.acknowledge}
            />
          ))}
        </ul>
      </div>
    </div>
  )
}

export default ErrorLedgerPanel
