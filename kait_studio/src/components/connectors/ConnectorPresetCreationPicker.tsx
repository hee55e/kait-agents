import { useEffect, useRef, useState } from 'react'
import { useTranslation } from '../../locales'
import { connectorPresetRepository } from './shared/connectorPresetRepository'
import type { ConnectorPresetSnapshot } from './shared/connectorPresetDraft'
import type { ConnectorPresetRecord } from './ConnectorPresetToolbar'
import { getConnectorApiErrorMessage } from './shared/apiError'

interface Props {
  /** Only mount for new entities. Default snapshot never re-links an existing entity. */
  onChange: (snapshot: ConnectorPresetSnapshot | null) => void
  canInitialize?: () => boolean
  onPendingChange?: (pending: boolean) => void
}
export default function ConnectorPresetCreationPicker({ onChange, canInitialize, onPendingChange }: Props) {
  const { t } = useTranslation()
  const [presets, setPresets] = useState<ConnectorPresetRecord[]>([])
  const [selected, setSelected] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  const callbacks = useRef({ onChange, canInitialize, onPendingChange })
  callbacks.current = { onChange, canInitialize, onPendingChange }
  const request = useRef(0)
  useEffect(() => {
    const generation = ++request.current
    callbacks.current.onPendingChange?.(true)
    connectorPresetRepository.list().then(rows => {
      if (generation !== request.current) return
      setPresets(rows)
      const defaultRow = rows.find(row => row.is_default)
      if (defaultRow && (callbacks.current.canInitialize?.() ?? true)) {
        setSelected(defaultRow.preset_id)
        callbacks.current.onChange(structuredClone(defaultRow.snapshot))
        setNotice([...defaultRow.warnings || [], ...defaultRow.exclusions || []].join(', '))
      }
    }).catch(caught => { if (generation === request.current) setError(getConnectorApiErrorMessage(caught, t('connectors.presets.loadError'))) })
      .finally(() => { if (generation === request.current) { setLoading(false); callbacks.current.onPendingChange?.(false) } })
    return () => { request.current++ }
  }, [t])
  const choose = async (id: string) => {
    const generation = ++request.current
    setError(null)
    if (!id) { setSelected(''); callbacks.current.onChange(null); setNotice(''); return }
    const row = presets.find(x => x.preset_id === id)
    if (!row) return
    setLoading(true)
    callbacks.current.onPendingChange?.(true)
    try {
      const result = await connectorPresetRepository.preview!(id, { allowed_tools: [], connector_settings: {} }, 'replace')
      if (generation !== request.current) return
      setSelected(id); callbacks.current.onChange(result.snapshot)
      setNotice([...result.warnings, ...result.exclusions].join(', '))
    } catch (caught) { if (generation === request.current) setError(getConnectorApiErrorMessage(caught, t('connectors.presets.loadError'))) }
    finally { if (generation === request.current) { setLoading(false); callbacks.current.onPendingChange?.(false) } }
  }
  return <section className="space-y-1 border-y border-ide-border/40 py-3" data-connector-preset-creation>
    <label className="flex flex-wrap items-center gap-2 text-xs">{t('connectors.presets.title')}
      <select value={selected} disabled={loading} onChange={event => void choose(event.target.value)} className="min-w-0 rounded border border-ide-border bg-ide-control-bg px-2 py-1" aria-label={t('connectors.presets.choose')}>
        <option value="">{loading ? t('connectors.presets.loading') : t('connectors.presets.none')}</option>
        {presets.map(row => <option key={row.preset_id} value={row.preset_id}>{row.is_default ? '★ ' : ''}{row.name}</option>)}
      </select>
    </label>
    <p className="text-xs text-ide-muted">{t('connectors.presets.draftOnly')}</p>
    {notice && <p role="status" className="text-xs text-ide-muted">{notice}</p>}
    {error && <p role="alert" className="text-xs text-[var(--status-danger-text)]">{error}</p>}
  </section>
}
