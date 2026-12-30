import { useTranslation, type UseTranslationReturn } from '../../locales'
import { AlertTriangle, CheckCircle2, LockKeyhole, RefreshCw, SlidersHorizontal } from 'lucide-react'

import type {
  ConnectorProfileEffectiveDomainView,
  ConnectorProfileEffectivePreview,
} from '../../api/connectorProfiles.contract'
import { getConnectorProfileAuthoringSpec } from './shared/connectorProfileAuthoringContract'

interface ConnectorProfileEffectivePreviewPanelProps {
  preview: ConnectorProfileEffectivePreview | null
  loading?: boolean
  error?: string | null
  onRefresh?: () => void
  compact?: boolean
}

interface FlatField {
  path: string
  value: unknown
}

function flattenFields(value: unknown, prefix = ''): FlatField[] {
  if (Array.isArray(value) || value === null || typeof value !== 'object') {
    return [{ path: prefix || '$', value }]
  }
  const entries = Object.entries(value as Record<string, unknown>)
  if (entries.length === 0) return [{ path: prefix || '$', value: {} }]
  return entries.flatMap(([key, child]) => flattenFields(child, prefix ? `${prefix}.${key}` : key))
}

function displayValue(value: unknown): string {
  if (typeof value === 'string') return value
  return JSON.stringify(value)
}

function fieldState(
  view: ConnectorProfileEffectiveDomainView,
  path: string,
  t: UseTranslationReturn['t'],
  deprecatedPaths: ReadonlySet<string>,
): {
  label: string
  className: string
  title: string
} {
  const source = view.provenance[path]
  const restriction = view.restrictions[path]
  if (deprecatedPaths.has(path)) {
    return {
      label: t('connectors.profilePreview.deprecated'),
      className: 'border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] text-[var(--status-warning-text)]',
      title: t('connectors.profilePreview.deprecatedHint'),
    }
  }
  const managedElsewhere = path.split('.').some((part) => part.startsWith('force_'))
  if (restriction) {
    return {
      label: t('connectors.profilePreview.clamped'),
      className: 'border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] text-[var(--status-warning-text)]',
      title: t('connectors.profilePreview.clampedHint', { attempted: restriction.attempted_source, restricted: restriction.restrictive_source, strategy: restriction.strategy }),
    }
  }
  if (managedElsewhere) {
    return {
      label: t('connectors.profilePreview.managedElsewhere'),
      className: 'border-violet-400/30 bg-violet-400/10 text-violet-200',
      title: t('connectors.profilePreview.managedHint'),
    }
  }
  if (source) {
    return {
      label: t('connectors.profilePreview.overridden'),
      className: 'border-sky-400/30 bg-sky-400/10 text-sky-200',
      title: source,
    }
  }
  return {
    label: t('connectors.profilePreview.inherited'),
    className: 'border-ide-border/60 bg-ide-panel text-ide-muted',
    title: view.default_source,
  }
}

function DomainPreview({
  connectorId,
  domain,
  view,
  compact,
}: {
  connectorId: string
  domain: string
  view: ConnectorProfileEffectiveDomainView
  compact?: boolean
}) {
  const { t } = useTranslation()
  const fields = flattenFields(view.config)
  const deprecatedPaths = new Set(
    getConnectorProfileAuthoringSpec(connectorId)?.domains
      .find((item) => item.domain === domain)
      ?.deprecatedPaths?.map((item) => item.path) || [],
  )
  const shownFields = compact ? fields.slice(0, 8) : fields
  return (
    <details className="rounded-xl border border-ide-border/60 bg-ide-panel/60" open={!compact}>
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-3 py-2.5">
        <span className="min-w-0">
          <span className="block truncate text-xs font-semibold text-ide-text">{domain}</span>
          <span className="block truncate text-[10px] text-ide-muted">{connectorId}</span>
        </span>
        <span className="shrink-0 rounded-full border border-ide-border/60 px-2 py-0.5 text-[9px] text-ide-muted">
          {t('connectors.profilePreview.fieldCount', { count: fields.length })}
        </span>
      </summary>
      <div className="border-t border-ide-border/40 px-3 py-2">
        {view.layers.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-1">
            {view.layers.map((layer) => (
              <span key={layer} className="rounded bg-ide-control-bg px-1.5 py-0.5 text-[9px] text-ide-muted">
                {layer}
              </span>
            ))}
          </div>
        )}
        <div className="space-y-1.5">
          {shownFields.map((field) => {
            const state = fieldState(view, field.path, t, deprecatedPaths)
            return (
              <div key={field.path} className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-2 rounded-lg px-2 py-1.5 hover:bg-ide-hover/40">
                <div className="min-w-0">
                  <div className="truncate font-mono text-[10px] text-ide-text" title={field.path}>{field.path}</div>
                  <div className="truncate font-mono text-[9px] text-ide-muted" title={displayValue(field.value)}>
                    {displayValue(field.value)}
                  </div>
                </div>
                <span title={state.title} className={`rounded-full border px-1.5 py-0.5 text-[8px] font-semibold uppercase tracking-wide ${state.className}`}>
                  {state.label}
                </span>
              </div>
            )
          })}
          {compact && fields.length > shownFields.length && (
            <div className="px-2 py-1 text-[10px] text-ide-muted">{t('connectors.profilePreview.moreFields', { count: fields.length - shownFields.length })}</div>
          )}
        </div>
      </div>
    </details>
  )
}

export default function ConnectorProfileEffectivePreviewPanel({
  preview,
  loading = false,
  error = null,
  onRefresh,
  compact = false,
}: ConnectorProfileEffectivePreviewPanelProps) {
  const { t } = useTranslation()
  return (
    <section className="rounded-2xl border border-ide-border/60 bg-ide-bg/40 p-3 sm:p-4" data-connector-profile-preview>
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-2">
          <SlidersHorizontal size={15} className="mt-0.5 shrink-0 text-ide-accent" />
          <div className="min-w-0">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-ide-text">{t('connectors.profilePreview.title')}</h4>
            <p className="mt-0.5 text-[10px] text-ide-muted">
              {t('connectors.profilePreview.subtitle')}
            </p>
          </div>
        </div>
        {onRefresh && (
          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-ide-border/60 px-2 py-1 text-[10px] text-ide-muted hover:text-ide-text disabled:opacity-50"
          >
            <RefreshCw size={11} className={loading ? 'animate-spin' : ''} /> {t('connectors.profilePreview.refresh')}
          </button>
        )}
      </div>

      {error && (
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-3 py-2 text-xs text-[var(--status-danger-text)]">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> {error}
        </div>
      )}

      {!error && loading && !preview && (
        <div className="mt-3 text-xs text-ide-muted">{t('connectors.profilePreview.resolving')}</div>
      )}

      {!error && !loading && !preview && (
        <div className="mt-3 rounded-lg border border-dashed border-ide-border/60 px-3 py-4 text-center text-xs text-ide-muted">
          {t('connectors.profilePreview.unavailable')}
        </div>
      )}

      {preview && (
        <div className="mt-3 space-y-3">
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="rounded-xl border border-ide-border/50 bg-ide-panel px-3 py-2">
              <div className="text-[9px] uppercase tracking-wider text-ide-muted">{t('connectors.profilePreview.settingProfile')}</div>
              <div className="mt-1 truncate text-xs font-medium text-ide-text">
                {preview.profile ? t('connectors.profilePreview.profileRevision', { name: preview.profile.name, revision: preview.profile.revision_number }) : t('connectors.profilePreview.defaultsOnly')}
              </div>
              <div className="mt-1 text-[9px] text-ide-muted">{preview.profile ? t(`connectors.profilePreview.trackingMode.${preview.profile.tracking_mode}`) : t('connectors.profilePreview.noAssignment')}</div>
            </div>
            <div className="rounded-xl border border-ide-border/50 bg-ide-panel px-3 py-2">
              <div className="text-[9px] uppercase tracking-wider text-ide-muted">{t('connectors.profilePreview.snapshotPreview')}</div>
              <div className="mt-1 truncate font-mono text-[10px] text-ide-text" title={preview.content_hash}>{preview.content_hash}</div>
              <div className="mt-1 text-[9px] text-ide-muted">{t('connectors.profilePreview.resolver', { name: preview.resolver })}</div>
            </div>
          </div>

          <div>
            <div className="mb-1.5 flex items-center gap-2 text-[10px] font-semibold uppercase tracking-wider text-ide-muted">
              <CheckCircle2 size={12} /> {t('connectors.profilePreview.connectionStatus')}
            </div>
            {preview.connection_bindings.length === 0 ? (
              <div className="rounded-lg border border-dashed border-ide-border/60 px-3 py-2 text-[10px] text-ide-muted">
                {t('connectors.profilePreview.noBindings')}
              </div>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {preview.connection_bindings.map((binding) => (
                  <span
                    key={`${binding.connector_id}:${binding.connector_instance_id}`}
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-1 text-[9px] ${binding.available ? 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]' : 'border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] text-[var(--status-warning-text)]'}`}
                    title={binding.expires_at || binding.connector_instance_id}
                  >
                    {binding.available ? <CheckCircle2 size={10} /> : <LockKeyhole size={10} />}
                    {binding.connector_id} · {binding.status}
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="grid gap-2 lg:grid-cols-2">
            {Object.entries(preview.configs).flatMap(([connectorId, domains]) => (
              Object.entries(domains).map(([domain, view]) => (
                <DomainPreview
                  key={`${connectorId}:${domain}`}
                  connectorId={connectorId}
                  domain={domain}
                  view={view}
                  compact={compact}
                />
              ))
            ))}
          </div>
        </div>
      )}
    </section>
  )
}
