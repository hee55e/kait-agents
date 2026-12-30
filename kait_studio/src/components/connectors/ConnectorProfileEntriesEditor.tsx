import clsx from 'clsx'
import { RotateCcw, Trash2 } from 'lucide-react'
import { useMemo } from 'react'

import type { ConnectorProfileEntries } from '../../api/connectorProfiles.contract'
import ConnectorProfileFieldControl from './shared/ConnectorProfileFieldControl'
import {
  getConnectorProfileAuthoringSpec,
  type ConnectorProfileFieldDescriptor,
} from './shared/connectorProfileAuthoringContract'
import { CONNECTOR_PROFILE_ADAPTERS } from './shared/connectorProfileRegistry'
import {
  cloneSparseConfigs,
  getSparsePath,
  hasSparsePath,
  isEmptySparseConfigs,
  pruneSparseConfigs,
  setSparsePath,
  unsetSparsePath,
  type ConnectorProfileSparseRecord,
} from './shared/connectorProfileSparse'

interface ConnectorProfileEntriesEditorProps {
  entries: ConnectorProfileEntries
  selectedConnectorId: string | null
  disabled?: boolean
  onEntriesChange: (entries: ConnectorProfileEntries) => void
  onSelectedConnectorIdChange: (connectorId: string) => void
}

function configsFor(entries: ConnectorProfileEntries, connectorId: string): ConnectorProfileSparseRecord {
  return cloneSparseConfigs(entries[connectorId]?.configs || {})
}

function updateConnectorConfigs(
  entries: ConnectorProfileEntries,
  connectorId: string,
  configs: ConnectorProfileSparseRecord,
): ConnectorProfileEntries {
  const next = { ...entries }
  const pruned = pruneSparseConfigs(configs)
  if (isEmptySparseConfigs(pruned)) delete next[connectorId]
  else next[connectorId] = { configs: pruned as Record<string, Record<string, unknown>> }
  return next
}

function ProfileFieldRow({
  domain,
  descriptor,
  configs,
  disabled,
  onSet,
  onInherit,
}: {
  domain: string
  descriptor: ConnectorProfileFieldDescriptor
  configs: ConnectorProfileSparseRecord
  disabled: boolean
  onSet: (path: readonly string[], value: unknown) => void
  onInherit: (path: readonly string[]) => void
}) {
  const path = [domain, ...descriptor.path]
  const authored = hasSparsePath(configs, path)
  const renderedValue = authored ? getSparsePath(configs, path) : descriptor.fallbackValue

  return (
    <div className={clsx('settings-row', descriptor.kind === 'stringList' && !descriptor.options?.length && 'settings-row--stacked')}>
      <div className="settings-row-content min-w-0">
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="settings-row-title">{descriptor.label}</div>
          <span className={clsx(
            'rounded-full border px-1.5 py-0.5 text-[8px] font-semibold uppercase tracking-wide',
            authored
              ? 'border-ide-accent/40 bg-ide-accent/10 text-ide-accent'
              : 'border-ide-border/60 text-ide-muted',
          )}>
            {authored ? 'Profile' : 'Inherit'}
          </span>
        </div>
        <p className="settings-row-description">{descriptor.description}</p>
        {!authored && (
          <p className="mt-1 text-[9px] text-ide-muted">
            Not stored in this revision. Runtime inherits the selected user/deployment default before lower scopes are composed.
          </p>
        )}
      </div>
      <div className={clsx('flex min-w-[190px] items-center justify-end gap-2', descriptor.kind === 'stringList' && !descriptor.options?.length && 'mt-2 w-full')}>
        <ConnectorProfileFieldControl
          descriptor={descriptor}
          value={renderedValue}
          disabled={disabled || !authored}
          onChange={(value) => onSet(path, value)}
        />
        {authored ? (
          <button
            type="button"
            disabled={disabled}
            className="settings-action-btn inline-flex items-center gap-1 px-2 py-1 text-[9px] disabled:opacity-50"
            onClick={() => onInherit(path)}
          >
            <RotateCcw size={10} /> Inherit
          </button>
        ) : (
          <button
            type="button"
            disabled={disabled}
            className="settings-action-btn inline-flex items-center gap-1 px-2 py-1 text-[9px] disabled:opacity-50"
            onClick={() => onSet(path, descriptor.fallbackValue)}
          >
            Override
          </button>
        )}
      </div>
    </div>
  )
}

export default function ConnectorProfileEntriesEditor({
  entries,
  selectedConnectorId,
  disabled = false,
  onEntriesChange,
  onSelectedConnectorIdChange,
}: ConnectorProfileEntriesEditorProps) {
  const activeConnectorId = selectedConnectorId || Object.keys(entries)[0] || CONNECTOR_PROFILE_ADAPTERS[0]?.connectorId || ''
  const spec = useMemo(() => getConnectorProfileAuthoringSpec(activeConnectorId), [activeConnectorId])
  const configs = useMemo(() => configsFor(entries, activeConnectorId), [activeConnectorId, entries])
  const authoredConnector = Boolean(entries[activeConnectorId])

  const setField = (path: readonly string[], value: unknown) => {
    onEntriesChange(updateConnectorConfigs(entries, activeConnectorId, setSparsePath(configs, path, value)))
  }

  const inheritField = (path: readonly string[]) => {
    onEntriesChange(updateConnectorConfigs(entries, activeConnectorId, unsetSparsePath(configs, path)))
  }

  const removeConnector = () => {
    const next = { ...entries }
    delete next[activeConnectorId]
    onEntriesChange(next)
  }

  return (
    <div className="mt-4 space-y-3" data-connector-profile-typed-editor>
      <div>
        <div className="text-[10px] font-semibold uppercase tracking-wider text-ide-muted">Connector adapters</div>
        <p className="mt-1 text-[10px] text-ide-muted">
          Select a Connector, then author only the typed leaves this reusable Profile should own.
        </p>
        <div className="mt-2 flex flex-wrap gap-1.5" role="tablist" aria-label="Connector Profile adapters">
          {CONNECTOR_PROFILE_ADAPTERS.map((adapter) => {
            const active = adapter.connectorId === activeConnectorId
            const included = Boolean(entries[adapter.connectorId])
            return (
              <button
                key={adapter.connectorId}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => onSelectedConnectorIdChange(adapter.connectorId)}
                className={clsx(
                  'rounded-full border px-2.5 py-1 text-[9px] transition-colors',
                  active
                    ? 'border-ide-accent/60 bg-ide-accent/10 text-ide-accent'
                    : included
                      ? 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]'
                      : 'border-ide-border/50 text-ide-muted hover:border-ide-accent/50 hover:text-ide-text',
                )}
              >
                {adapter.label}{included ? ' · included' : ''}
              </button>
            )
          })}
        </div>
      </div>

      {spec ? (
        <div className="rounded-xl border border-ide-border/60 bg-ide-bg/30">
          <div className="flex flex-wrap items-start justify-between gap-2 border-b border-ide-border/40 px-3 py-2.5">
            <div>
              <div className="text-xs font-semibold text-ide-text">{spec.title}</div>
              <div className="mt-0.5 font-mono text-[9px] text-ide-muted">{activeConnectorId}</div>
            </div>
            <div className="flex items-center gap-2">
              <span className={clsx(
                'rounded-full border px-2 py-0.5 text-[8px] font-semibold uppercase tracking-wide',
                authoredConnector
                  ? 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]'
                  : 'border-ide-border/60 text-ide-muted',
              )}>
                {authoredConnector ? 'Included' : 'No authored leaves'}
              </span>
              {authoredConnector && (
                <button
                  type="button"
                  disabled={disabled}
                  onClick={removeConnector}
                  className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[9px] text-[var(--status-danger-text)] hover:bg-[var(--status-danger-surface)] disabled:opacity-50"
                >
                  <Trash2 size={10} /> Remove Connector
                </button>
              )}
            </div>
          </div>

          <div className="space-y-3 p-3">
            {spec.domains.map((domain) => (
              <section key={domain.domain} className="rounded-xl border border-ide-border/50 bg-ide-panel/35">
                <div className="border-b border-ide-border/40 px-3 py-2">
                  <h4 className="text-xs font-semibold text-ide-text">{domain.title}</h4>
                  <p className="mt-0.5 text-[9px] text-ide-muted">{domain.description}</p>
                </div>
                <div className="divide-y divide-ide-border/30 px-3">
                  {domain.fields.map((descriptor) => (
                    <ProfileFieldRow
                      key={`${domain.domain}:${descriptor.id}`}
                      domain={domain.domain}
                      descriptor={descriptor}
                      configs={configs}
                      disabled={disabled}
                      onSet={setField}
                      onInherit={inheritField}
                    />
                  ))}
                </div>
                {domain.managedElsewherePaths?.length ? (
                  <div className="border-t border-ide-border/40 px-3 py-2 text-[9px] text-ide-muted">
                    Managed elsewhere: {domain.managedElsewherePaths.join(', ')}
                  </div>
                ) : null}
              </section>
            ))}
          </div>
        </div>
      ) : (
        <div className="rounded-xl border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-3 py-2 text-xs text-[var(--status-danger-text)]">
          This Connector does not have a registered secret-free typed Profile adapter.
        </div>
      )}
    </div>
  )
}
