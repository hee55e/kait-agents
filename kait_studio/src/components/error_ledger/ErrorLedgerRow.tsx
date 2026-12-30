import clsx from 'clsx'
import { AlertTriangle, ChevronDown, ChevronRight, CircleAlert, Loader2 } from 'lucide-react'

import { useTranslation } from '../../locales'
import type { ErrorLedgerGroup } from '../../api/errorLedger.contract'
import ErrorLedgerAckForm from './ErrorLedgerAckForm'
import {
  absoluteTime,
  confidenceLabel,
  faultLabel,
  reachSummary,
  relativeTime,
  severityLabel,
  statusLabel,
  statusTone,
} from './errorLedgerFormat'

interface ErrorLedgerRowProps {
  group: ErrorLedgerGroup
  expanded: boolean
  detail: ErrorLedgerGroup | null
  detailLoading: boolean
  detailError: string | null
  ackPending: boolean
  ackError: string | null
  onToggle: (fingerprint: string) => void
  onAcknowledge: (fingerprint: string, note: string, action: string | null) => Promise<void>
}

/**
 * One fingerprint as a collapsed line, and everything about it when opened.
 *
 * The collapsed line carries only what the owner can act on at a glance: what
 * broke in plain Korean, how loud it is, when it last happened, and whether it
 * has already been acknowledged. The evidence -- verbatim log line, traceback,
 * previously failed attempts -- is behind the expansion, because that is the
 * material that made the old log view unreadable.
 */
function ErrorLedgerRow({
  group,
  expanded,
  detail,
  detailLoading,
  detailError,
  ackPending,
  ackError,
  onToggle,
  onAcknowledge,
}: ErrorLedgerRowProps) {
  const { t, locale } = useTranslation()
  const tone = statusTone(group.status)
  const body = detail ?? group
  const priorAttempts = body.fix_brief?.prior_attempts ?? []

  return (
    <li className={clsx('error-ledger-row', expanded && 'is-expanded', `is-${tone}`)}>
      <button
        type="button"
        className="error-ledger-row__summary"
        onClick={() => onToggle(group.fingerprint)}
        aria-expanded={expanded}
      >
        {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <span className={clsx('error-ledger-chip', `error-ledger-chip--${tone}`)}>
          {statusLabel(group.status, t)}
        </span>
        <span className="error-ledger-row__title">{group.explanation.title}</span>
        <span
          className={clsx('error-ledger-severity', `error-ledger-severity--${group.explanation.severity}`)}
          title={severityLabel(group.explanation.severity, t)}
        >
          {severityLabel(group.explanation.severity, t)}
        </span>
        <span className="error-ledger-row__count">
          {t('errorLedger.row.occurrences', { count: group.occurrence_count })}
        </span>
        <span className="error-ledger-row__time" title={absoluteTime(group.last_seen, locale)}>
          {relativeTime(group.last_seen, t)}
        </span>
      </button>

      {expanded ? (
        <div className="error-ledger-row__body">
          {group.recurrence ? (
            <div className="error-ledger-verdict">
              <AlertTriangle size={14} />
              <div>
                <p className="error-ledger-verdict__line">{group.recurrence.verdict}</p>
                <p className="error-ledger-verdict__note">
                  {t('errorLedger.recurrence.triedBefore', { note: group.recurrence.ack_note })}
                </p>
                <p className="error-ledger-verdict__meta">
                  {t('errorLedger.recurrence.since', {
                    at: absoluteTime(group.recurrence.acknowledged_at, locale),
                    count: group.recurrence.occurrences_after_ack,
                  })}
                </p>
              </div>
            </div>
          ) : null}

          <dl className="error-ledger-explain">
            <dt>{t('errorLedger.explain.whatHappened')}</dt>
            <dd>{group.explanation.what_happened}</dd>
            <dt>{t('errorLedger.explain.why')}</dt>
            <dd>{group.explanation.why}</dd>
            <dt>{t('errorLedger.explain.impact')}</dt>
            <dd>{group.explanation.impact}</dd>
            <dt>{t('errorLedger.explain.whereToLook')}</dt>
            <dd>{group.explanation.where_to_look}</dd>
          </dl>

          <div className="error-ledger-meta">
            <span>{t('errorLedger.meta.fault', { value: faultLabel(group.explanation.whose_fault, t) })}</span>
            <span>
              {t('errorLedger.meta.confidence', {
                value: confidenceLabel(group.explanation.confidence, t),
              })}
            </span>
            <span>{t('errorLedger.meta.rule', { value: group.explanation.rule_id })}</span>
            <span>{t('errorLedger.meta.fingerprint', { value: group.fingerprint })}</span>
            <span>{t('errorLedger.meta.incidents', { count: group.incident_count })}</span>
            {reachSummary(group, t) ? <span>{reachSummary(group, t)}</span> : null}
          </div>

          {group.ack ? (
            <div className="error-ledger-prior">
              <p className="error-ledger-prior__title">
                {t('errorLedger.prior.acked', {
                  by: group.ack.acknowledged_by,
                  at: absoluteTime(group.ack.acknowledged_at, locale),
                })}
              </p>
              <p className="error-ledger-prior__note">{group.ack.ack_note}</p>
            </div>
          ) : null}

          {priorAttempts.length > 0 ? (
            <div className="error-ledger-prior">
              <p className="error-ledger-prior__title">{t('errorLedger.prior.attempts')}</p>
              <ul className="error-ledger-prior__list">
                {priorAttempts.map((attempt) => (
                  <li key={attempt}>{attempt}</li>
                ))}
              </ul>
            </div>
          ) : null}

          {detailLoading && !detail ? (
            <p className="error-ledger-inline-status">
              <Loader2 size={12} className="error-ledger-spin" />
              {t('errorLedger.detail.loading')}
            </p>
          ) : null}
          {detailError ? (
            <p className="error-ledger-inline-status error-ledger-inline-status--error">
              <CircleAlert size={12} />
              {detailError}
            </p>
          ) : null}

          {body.raw_sample.length > 0 ? (
            <div className="error-ledger-raw">
              <p className="error-ledger-raw__title">{t('errorLedger.raw.title')}</p>
              {/* Byte-identical to the JSONL line on disk. Do not reformat. */}
              {body.raw_sample.map((line, index) => (
                <pre key={`${group.fingerprint}-raw-${index}`} className="error-ledger-raw__line">
                  {line}
                </pre>
              ))}
            </div>
          ) : null}

          {body.representative_traceback ? (
            <details className="error-ledger-traceback">
              <summary>{t('errorLedger.traceback.title')}</summary>
              <pre>{body.representative_traceback}</pre>
            </details>
          ) : null}

          {body.fix_brief ? (
            <details className="error-ledger-brief">
              <summary>{t('errorLedger.brief.title')}</summary>
              <p className="error-ledger-brief__summary">{body.fix_brief.summary}</p>
              {body.fix_brief.suspect_files.length > 0 ? (
                <ul className="error-ledger-brief__list">
                  {body.fix_brief.suspect_files.map((file) => (
                    <li key={file}>{file}</li>
                  ))}
                </ul>
              ) : null}
              {body.fix_brief.proposed_checks.length > 0 ? (
                <ol className="error-ledger-brief__list">
                  {body.fix_brief.proposed_checks.map((check) => (
                    <li key={check}>{check}</li>
                  ))}
                </ol>
              ) : null}
              <p className="error-ledger-brief__notice">{t('errorLedger.brief.notDispatched')}</p>
            </details>
          ) : null}

          <ErrorLedgerAckForm
            fingerprint={group.fingerprint}
            pending={ackPending}
            error={ackError}
            onSubmit={(note, action) => onAcknowledge(group.fingerprint, note, action)}
          />
        </div>
      ) : null}
    </li>
  )
}

export default ErrorLedgerRow
