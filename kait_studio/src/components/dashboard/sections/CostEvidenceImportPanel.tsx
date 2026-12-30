import { useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { CheckCircle2, FileSearch, Hash, ShieldCheck, UploadCloud } from 'lucide-react'
import { useTranslation } from '../../../locales'
import type { TranslationKey } from '../../../locales'
import {
  dashboardApi,
  type DashboardCostImportReceipt,
  type DashboardOperatingCostImportRow,
  type DashboardProviderBillingImportRow,
} from '../services/dashboardApi'

type CostImportKind = 'provider_billing' | 'operating_cost'

interface CostEvidenceImportPanelProps {
  periodLabel: string
  periodStart: string
  periodEnd: string
  onImported: (kind: CostImportKind) => void
}

const IMPORT_KIND_LABELS: Record<CostImportKind, TranslationKey> = {
  provider_billing: 'dashboard.cost.import.kind.providerBilling',
  operating_cost: 'dashboard.cost.import.kind.operatingCost',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function readFileAsArrayBuffer(file: File): Promise<ArrayBuffer> {
  if (typeof file.arrayBuffer === 'function') {
    return file.arrayBuffer()
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(reader.error || new Error())
    reader.onload = () => {
      if (reader.result instanceof ArrayBuffer) resolve(reader.result)
      else reject(new Error())
    }
    reader.readAsArrayBuffer(file)
  })
}

async function calculateFileSha256(file: File): Promise<string> {
  if (!globalThis.crypto?.subtle) throw new Error()
  const bytes = await readFileAsArrayBuffer(file)
  const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

function parseRowsArray(
  raw: string,
  t: (key: TranslationKey, params?: Record<string, string | number>) => string
): Record<string, unknown>[] {
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    throw new Error(t('dashboard.cost.import.errors.invalidJson'))
  }
  if (!Array.isArray(parsed)) throw new Error(t('dashboard.cost.import.errors.rowsArray'))
  if (parsed.length === 0) throw new Error(t('dashboard.cost.import.errors.rowsRequired'))
  if (parsed.length > 500) throw new Error(t('dashboard.cost.import.errors.tooManyRows'))
  const invalidIndex = parsed.findIndex((row) => !isRecord(row))
  if (invalidIndex >= 0) {
    throw new Error(t('dashboard.cost.import.errors.rowObject', { row: invalidIndex + 1 }))
  }
  return parsed as Record<string, unknown>[]
}

function requireRowField(
  condition: boolean,
  row: number,
  field: string,
  t: (key: TranslationKey, params?: Record<string, string | number>) => string
): void {
  if (!condition) throw new Error(t('dashboard.cost.import.errors.rowField', { row, field }))
}

function parseProviderRows(
  raw: string,
  t: (key: TranslationKey, params?: Record<string, string | number>) => string
): DashboardProviderBillingImportRow[] {
  const rows = parseRowsArray(raw, t)
  const providers = new Set<string>()
  return rows.map((row, index) => {
    const number = index + 1
    const provider = typeof row.provider === 'string' ? row.provider.trim().toLowerCase() : ''
    requireRowField(Boolean(provider) && provider.length <= 80, number, 'provider', t)
    requireRowField(row.currency === 'USD' || row.currency === 'KRW', number, 'currency', t)
    requireRowField(typeof row.amount === 'number' && Number.isFinite(row.amount) && row.amount >= 0, number, 'amount', t)
    requireRowField(row.coverage_status === 'complete' || row.coverage_status === 'partial', number, 'coverage_status', t)
    requireRowField(
      row.source_kind === 'invoice' || row.source_kind === 'billing_export' || row.source_kind === 'billing_api' || row.source_kind === 'manual',
      number,
      'source_kind',
      t
    )
    requireRowField(row.source_ref === undefined || row.source_ref === null || typeof row.source_ref === 'string', number, 'source_ref', t)
    if (providers.has(provider)) {
      throw new Error(t('dashboard.cost.import.errors.duplicateValue', { field: 'provider', value: provider }))
    }
    providers.add(provider)
    return row as unknown as DashboardProviderBillingImportRow
  })
}

function parseOperatingRows(
  raw: string,
  t: (key: TranslationKey, params?: Record<string, string | number>) => string
): DashboardOperatingCostImportRow[] {
  const rows = parseRowsArray(raw, t)
  const entryKeys = new Set<string>()
  const allowedScopes = new Set(['user', 'institution', 'course', 'project', 'student', 'task', 'session'])
  return rows.map((row, index) => {
    const number = index + 1
    const entryKey = typeof row.entry_key === 'string' ? row.entry_key.trim() : ''
    requireRowField(Boolean(entryKey) && entryKey.length <= 255, number, 'entry_key', t)
    requireRowField(['server', 'storage', 'support', 'software', 'other'].includes(String(row.category)), number, 'category', t)
    requireRowField(row.currency === 'USD' || row.currency === 'KRW', number, 'currency', t)
    requireRowField(typeof row.amount === 'number' && Number.isFinite(row.amount) && row.amount >= 0, number, 'amount', t)
    requireRowField(
      row.source_kind === 'invoice' || row.source_kind === 'billing_export' || row.source_kind === 'timesheet' || row.source_kind === 'manual',
      number,
      'source_kind',
      t
    )
    requireRowField(row.source_ref === undefined || row.source_ref === null || typeof row.source_ref === 'string', number, 'source_ref', t)
    requireRowField(row.note === undefined || row.note === null || typeof row.note === 'string', number, 'note', t)
    const scopeType = row.allocation_scope_type
    const scopeKey = row.allocation_scope_key
    const scopeLabel = row.allocation_scope_label
    const hasScopeType = typeof scopeType === 'string' && scopeType.length > 0
    const hasScopeKey = typeof scopeKey === 'string' && scopeKey.trim().length > 0
    requireRowField(!hasScopeType || allowedScopes.has(String(scopeType)), number, 'allocation_scope_type', t)
    requireRowField(hasScopeType === hasScopeKey, number, 'allocation_scope_type/allocation_scope_key', t)
    requireRowField(scopeLabel === undefined || scopeLabel === null || (hasScopeType && typeof scopeLabel === 'string'), number, 'allocation_scope_label', t)
    if (entryKeys.has(entryKey)) {
      throw new Error(t('dashboard.cost.import.errors.duplicateValue', { field: 'entry_key', value: entryKey }))
    }
    entryKeys.add(entryKey)
    return row as unknown as DashboardOperatingCostImportRow
  })
}

export default function CostEvidenceImportPanel({
  periodLabel,
  periodStart,
  periodEnd,
  onImported,
}: CostEvidenceImportPanelProps) {
  const { t, locale } = useTranslation()
  const [kind, setKind] = useState<CostImportKind>('provider_billing')
  const [importKey, setImportKey] = useState('')
  const [sourceName, setSourceName] = useState('')
  const [sourceRef, setSourceRef] = useState('')
  const [reason, setReason] = useState('')
  const [normalizedRows, setNormalizedRows] = useState('[]')
  const [sourceFile, setSourceFile] = useState<File | null>(null)
  const [sourceSha256, setSourceSha256] = useState('')
  const [hashing, setHashing] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [receipt, setReceipt] = useState<DashboardCostImportReceipt | null>(null)
  const hashSequenceRef = useRef(0)

  const handleFileChange = async (file: File | null) => {
    const sequence = ++hashSequenceRef.current
    setSourceFile(file)
    setSourceSha256('')
    setReceipt(null)
    setError(null)
    if (!file) return

    setHashing(true)
    try {
      const digest = await calculateFileSha256(file)
      if (sequence !== hashSequenceRef.current) return
      setSourceSha256(digest)
    } catch (caught: unknown) {
      if (sequence !== hashSequenceRef.current) return
      setError(t('dashboard.cost.import.errors.hashUnavailable'))
    } finally {
      if (sequence === hashSequenceRef.current) setHashing(false)
    }
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    setReceipt(null)

    const requiredFields: Array<[string, string]> = [
      [importKey, t('dashboard.cost.import.fields.importKey')],
      [sourceName, t('dashboard.cost.import.fields.sourceName')],
      [sourceRef, t('dashboard.cost.import.fields.sourceRef')],
      [reason, t('dashboard.cost.import.fields.reason')],
    ]
    const missing = requiredFields.find(([value]) => !value.trim())
    if (missing) {
      setError(t('dashboard.cost.import.errors.fieldRequired', { field: missing[1] }))
      return
    }
    if (!sourceFile) {
      setError(t('dashboard.cost.import.errors.fileRequired'))
      return
    }
    if (!sourceSha256) {
      setError(t('dashboard.cost.import.errors.hashRequired'))
      return
    }

    let providerRows: DashboardProviderBillingImportRow[] = []
    let operatingRows: DashboardOperatingCostImportRow[] = []
    try {
      if (kind === 'provider_billing') providerRows = parseProviderRows(normalizedRows, t)
      else operatingRows = parseOperatingRows(normalizedRows, t)
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : t('dashboard.cost.import.errors.invalidJson'))
      return
    }

    const base = {
      import_key: importKey.trim(),
      period_start: periodStart,
      period_end: periodEnd,
      source_name: sourceName.trim(),
      source_ref: sourceRef.trim(),
      source_file_name: sourceFile.name,
      source_sha256: sourceSha256,
      reason: reason.trim(),
    }

    setSubmitting(true)
    try {
      const nextReceipt = kind === 'provider_billing'
        ? await dashboardApi.importProviderBilling({
            ...base,
            statements: providerRows,
          })
        : await dashboardApi.importOperatingCosts({
            ...base,
            entries: operatingRows,
          })
      setReceipt(nextReceipt)
      onImported(kind)
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : t('dashboard.cost.import.errors.unknown'))
    } finally {
      setSubmitting(false)
    }
  }

  const rowHintKey: TranslationKey = kind === 'provider_billing'
    ? 'dashboard.cost.import.rows.providerHint'
    : 'dashboard.cost.import.rows.operatingHint'

  return (
    <section className="dashboard-feature-card dashboard-col-12 dashboard-cost-import">
      <div className="dashboard-usage-section__subheader">
        <div>
          <p className="dashboard-eyebrow">
            <ShieldCheck size={12} className="dashboard-kpi-icon" aria-hidden="true" />
            {' '}{t('dashboard.cost.import.title')}
          </p>
          <h3 className="text-sm font-semibold text-ide-text">{t('dashboard.cost.import.headline')}</h3>
          <p className="dashboard-support-copy mt-1">{t('dashboard.cost.import.description')}</p>
        </div>
        <span className="kait-status-badge kait-status-badge--info">{t('dashboard.cost.import.adminBadge')}</span>
      </div>

      <div className="dashboard-cost-import__boundary mt-3">
        <FileSearch size={15} aria-hidden="true" />
        <p>{t('dashboard.cost.import.boundary')}</p>
      </div>

      <form className="dashboard-cost-import__form mt-3" onSubmit={handleSubmit}>
        <div className="dashboard-cost-import__grid">
          <label className="dashboard-cost-import__field">
            <span>{t('dashboard.cost.import.fields.kind')}</span>
            <select
              value={kind}
              onChange={(event) => {
                setKind(event.target.value as CostImportKind)
                setReceipt(null)
                setError(null)
              }}
              disabled={submitting}
            >
              <option value="provider_billing">{t(IMPORT_KIND_LABELS.provider_billing)}</option>
              <option value="operating_cost">{t(IMPORT_KIND_LABELS.operating_cost)}</option>
            </select>
          </label>

          <label className="dashboard-cost-import__field">
            <span>{t('dashboard.cost.import.fields.importKey')}</span>
            <input
              type="text"
              value={importKey}
              onChange={(event) => setImportKey(event.target.value)}
              placeholder={t('dashboard.cost.import.placeholders.importKey', { kind, period: periodLabel })}
              maxLength={255}
              disabled={submitting}
            />
          </label>

          <label className="dashboard-cost-import__field">
            <span>{t('dashboard.cost.import.fields.sourceName')}</span>
            <input
              type="text"
              value={sourceName}
              onChange={(event) => setSourceName(event.target.value)}
              placeholder={t('dashboard.cost.import.placeholders.sourceName')}
              maxLength={120}
              disabled={submitting}
            />
          </label>

          <label className="dashboard-cost-import__field">
            <span>{t('dashboard.cost.import.fields.sourceRef')}</span>
            <input
              type="text"
              value={sourceRef}
              onChange={(event) => setSourceRef(event.target.value)}
              placeholder={t('dashboard.cost.import.placeholders.sourceRef')}
              maxLength={2000}
              disabled={submitting}
            />
          </label>
        </div>

        <div className="dashboard-cost-import__period">
          <strong>{t('dashboard.cost.import.period')}</strong>
          <span>{t('dashboard.cost.import.periodValue', { start: periodStart, end: periodEnd })}</span>
        </div>

        <label className="dashboard-cost-import__file">
          <span className="dashboard-cost-import__file-label">
            <UploadCloud size={15} aria-hidden="true" />
            {t('dashboard.cost.import.fields.sourceFile')}
          </span>
          <input
            type="file"
            onChange={(event) => void handleFileChange(event.target.files?.[0] || null)}
            disabled={submitting || hashing}
          />
        </label>

        <div className="dashboard-cost-import__hash" aria-live="polite">
          <Hash size={14} aria-hidden="true" />
          {hashing ? (
            <span>{t('dashboard.cost.import.state.hashing')}</span>
          ) : sourceFile && sourceSha256 ? (
            <span>
              <strong>{sourceFile.name}</strong>
              <code>{sourceSha256}</code>
            </span>
          ) : (
            <span>{t('dashboard.cost.import.state.noFile')}</span>
          )}
        </div>

        <label className="dashboard-cost-import__field dashboard-cost-import__field--full">
          <span>{t('dashboard.cost.import.fields.reason')}</span>
          <input
            type="text"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder={t('dashboard.cost.import.placeholders.reason')}
            maxLength={2000}
            disabled={submitting}
          />
        </label>

        <label className="dashboard-cost-import__field dashboard-cost-import__field--full">
          <span>{t('dashboard.cost.import.fields.normalizedRows')}</span>
          <textarea
            value={normalizedRows}
            onChange={(event) => setNormalizedRows(event.target.value)}
            rows={10}
            spellCheck={false}
            disabled={submitting}
          />
          <small>{t(rowHintKey)}</small>
        </label>

        {error && (
          <div className="dashboard-cost-import__feedback dashboard-cost-import__feedback--error" role="alert">
            {error}
          </div>
        )}

        {receipt && (
          <div className="dashboard-cost-import__receipt" role="status">
            <CheckCircle2 size={16} aria-hidden="true" />
            <div>
              <strong>
                {receipt.action === 'reused'
                  ? t('dashboard.cost.import.success.reused')
                  : t('dashboard.cost.import.success.applied')}
              </strong>
              <span>
                {t('dashboard.cost.import.success.counts', {
                  rows: receipt.row_count,
                  created: receipt.created_count,
                  updated: receipt.updated_count,
                  reused: receipt.reused_count,
                })}
              </span>
              <code>{receipt.import_key} · {receipt.import_batch_id}</code>
              <span>{new Intl.DateTimeFormat(locale === 'ko' ? 'ko-KR' : 'en-US', {
                dateStyle: 'medium',
                timeStyle: 'short',
                timeZone: 'UTC',
              }).format(new Date(receipt.created_at))} UTC</span>
            </div>
          </div>
        )}

        <div className="dashboard-cost-import__actions">
          <button type="submit" className="btn-primary" disabled={submitting || hashing}>
            <UploadCloud size={14} aria-hidden="true" />
            {submitting ? t('dashboard.cost.import.actions.submitting') : t('dashboard.cost.import.actions.submit')}
          </button>
          <span>{t('dashboard.cost.import.actions.serverValidation')}</span>
        </div>
      </form>
    </section>
  )
}
