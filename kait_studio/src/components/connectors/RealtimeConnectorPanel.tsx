import { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  BellRing,
  Loader2,
  Radio,
  RefreshCw,
  Save,
  Sparkles,
} from 'lucide-react'
import clsx from 'clsx'
import { type SyncActionType, type SyncTargetType } from '../../services/eventBus'
import { useTranslation } from '../../locales'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import {
  ALL_REALTIME_ACTIONS,
  ALL_REALTIME_TARGETS,
  getDefaultRealtimeActivityConfig,
  loadRealtimeActivityConfig,
  saveRealtimeActivityConfig,
  toRealtimeActivityConnectorOptions,
  type RealtimeActivityConfig,
} from '../../services/realtimeActivityConfig'
import {
  REALTIME_ACTIVITY_ACTION_LABEL_KEYS,
  REALTIME_ACTIVITY_TARGET_LABEL_KEYS,
} from '../../services/realtimeActivity.contracts'
import { reconfigureRealtimeActivityConnector } from '../../services/realtimeActivityConnector'
import { SettingsSwitch } from '../settings/shared/SettingsSwitch'

function toggleStringItem<T extends string>(items: T[], value: T): T[] {
  if (items.includes(value)) {
    return items.filter((item) => item !== value)
  }
  return [...items, value]
}

interface ToggleRowProps {
  title: string
  subtitle: string
  checked: boolean
  onChange: (checked: boolean) => void
}

function ToggleRow({ title, subtitle, checked, onChange }: ToggleRowProps) {
  return (
    <div className="settings-row">
      <div className="settings-row-content">
        <div className="settings-row-title">{title}</div>
        <div className="settings-row-subtitle">{subtitle}</div>
      </div>
      <SettingsSwitch variant="settings-row" checked={checked} onChange={onChange} ariaLabel={title} />
    </div>
  )
}

function RealtimeConnectorPanel({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const { error, success, clearError, clearAll, showError, showSuccess } = useConnectorFeedback()
  const [config, setConfig] = useState<RealtimeActivityConfig>(getDefaultRealtimeActivityConfig())

  const loadConfig = useCallback(async () => {
    try {
      setLoading(true)
      clearError()
      const next = await loadRealtimeActivityConfig()
      setConfig(next)
    } catch (err) {
      console.error('Failed to load realtime connector config:', err)
      showError(t('realtimeConnector.messages.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [clearError, showError, t])

  useEffect(() => {
    void loadConfig()
  }, [loadConfig])

  const handleSave = async () => {
    try {
      setSaving(true)
      clearAll()
      await saveRealtimeActivityConfig(config)
      reconfigureRealtimeActivityConnector(toRealtimeActivityConnectorOptions(config))
      showSuccess(t('realtimeConnector.messages.saved'), 3000)
    } catch (err) {
      console.error('Failed to save realtime connector config:', err)
      showError(t('realtimeConnector.messages.saveFailed'))
    } finally {
      setSaving(false)
    }
  }

  const setBooleanField = (key: keyof RealtimeActivityConfig, value: boolean) => {
    setConfig((prev) => ({ ...prev, [key]: value }))
  }

  const toggleTarget = (target: SyncTargetType) => {
    setConfig((prev) => ({
      ...prev,
      allowed_targets: toggleStringItem(prev.allowed_targets, target),
    }))
  }

  const toggleAction = (action: SyncActionType) => {
    setConfig((prev) => ({
      ...prev,
      allowed_actions: toggleStringItem(prev.allowed_actions, action),
    }))
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-8">
        <Loader2 size={24} className="animate-spin text-ide-accent" />
      </div>
    )
  }

  return (
    <div className={clsx('settings-section', embedded && 'pt-0')}>
      {!embedded && (
        <div className="settings-section-header">
          <div className="settings-section-icon settings-section-icon--blue">
            <Activity size={18} />
          </div>
          <div className="flex-1">
            <div className="settings-section-title">{t('realtimeConnector.title')}</div>
            <div className="settings-section-subtitle">{t('realtimeConnector.subtitle')}</div>
          </div>
          <button onClick={() => void loadConfig()} className="btn-icon" title={t('common.refresh')}>
            <RefreshCw size={14} />
          </button>
        </div>
      )}

      <ConnectorStatusToast error={error} success={success} />

      <div className="settings-group">
        <div className="label-surface surface-divider-bottom px-4 py-2.5">
          <div className="text-xs font-semibold text-ide-text">{t('realtimeConnector.streamPolicy.title')}</div>
          <div className="text-[11px] text-ide-muted mt-0.5">{t('realtimeConnector.streamPolicy.subtitle')}</div>
        </div>
        <ToggleRow
          title={t('realtimeConnector.streamPolicy.enabled')}
          subtitle={t('realtimeConnector.streamPolicy.enabledDesc')}
          checked={config.enabled}
          onChange={(value) => setBooleanField('enabled', value)}
        />
        <ToggleRow
          title={t('realtimeConnector.streamPolicy.includeCompletions')}
          subtitle={t('realtimeConnector.streamPolicy.includeCompletionsDesc')}
          checked={config.include_completion_events}
          onChange={(value) => setBooleanField('include_completion_events', value)}
        />
        <ToggleRow
          title={t('realtimeConnector.streamPolicy.includeResourceUpdates')}
          subtitle={t('realtimeConnector.streamPolicy.includeResourceUpdatesDesc')}
          checked={config.include_resource_updates}
          onChange={(value) => setBooleanField('include_resource_updates', value)}
        />
        <ToggleRow
          title={t('realtimeConnector.streamPolicy.includeAlerts')}
          subtitle={t('realtimeConnector.streamPolicy.includeAlertsDesc')}
          checked={config.include_alert_events}
          onChange={(value) => setBooleanField('include_alert_events', value)}
        />
      </div>

      <div className="settings-group">
        <div className="label-surface surface-divider-bottom px-4 py-2.5">
          <div className="text-xs font-semibold text-ide-text flex items-center gap-2">
            <BellRing size={14} />
            <span>{t('realtimeConnector.notifications.title')}</span>
          </div>
          <div className="text-[11px] text-ide-muted mt-0.5">{t('realtimeConnector.notifications.subtitle')}</div>
        </div>
        <ToggleRow
          title={t('realtimeConnector.notifications.enable')}
          subtitle={t('realtimeConnector.notifications.enableDesc')}
          checked={config.enable_native_notification}
          onChange={(value) => setBooleanField('enable_native_notification', value)}
        />
        <ToggleRow
          title={t('realtimeConnector.notifications.requestPermission')}
          subtitle={t('realtimeConnector.notifications.requestPermissionDesc')}
          checked={config.request_permission_on_start}
          onChange={(value) => setBooleanField('request_permission_on_start', value)}
        />
        <ToggleRow
          title={t('realtimeConnector.notifications.backgroundOnly')}
          subtitle={t('realtimeConnector.notifications.backgroundOnlyDesc')}
          checked={config.native_notification_background_only}
          onChange={(value) => setBooleanField('native_notification_background_only', value)}
        />
      </div>

      <div className="settings-group">
        <div className="label-surface surface-divider-bottom flex items-center justify-between gap-3 px-4 py-2.5">
          <div className="text-xs font-semibold text-ide-text flex items-center gap-2">
            <Radio size={14} />
            <span>{t('realtimeConnector.allowedTargets.title')}</span>
          </div>
          <button
            className="btn-secondary text-xs px-2 py-1 h-auto"
            onClick={() =>
              setConfig((prev) => ({
                ...prev,
                allowed_targets: [...ALL_REALTIME_TARGETS],
              }))
            }
          >
            {t('realtimeConnector.selectAll')}
          </button>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 p-3">
          {ALL_REALTIME_TARGETS.map((target) => (
            <button
              type="button"
              key={target}
              onClick={() => toggleTarget(target)}
              className={clsx(
                'group flex items-center gap-2 rounded-lg border px-2.5 py-2 text-xs transition-all',
                config.allowed_targets.includes(target)
                  ? 'text-ide-text ring-1 ring-ide-accent/15'
                  : 'border-ide-border/80 bg-ide-bg text-ide-muted hover:border-ide-muted hover:text-ide-text'
              )}
            >
              <span
                className={clsx(
                  'w-1.5 h-1.5 rounded-full',
                  config.allowed_targets.includes(target) ? 'bg-ide-accent' : ''
                )}
              />
              <span className="truncate">{t(REALTIME_ACTIVITY_TARGET_LABEL_KEYS[target] || 'realtimeActivity.unknown')}</span>
            </button>
          ))}
        </div>
      </div>

      <div className="settings-group">
        <div className="label-surface surface-divider-bottom flex items-center justify-between gap-3 px-4 py-2.5">
          <div className="text-xs font-semibold text-ide-text flex items-center gap-2">
            <Sparkles size={14} />
            <span>{t('realtimeConnector.allowedActions.title')}</span>
          </div>
          <button
            className="btn-secondary text-xs px-2 py-1 h-auto"
            onClick={() =>
              setConfig((prev) => ({
                ...prev,
                allowed_actions: [...ALL_REALTIME_ACTIONS],
              }))
            }
          >
            {t('realtimeConnector.selectAll')}
          </button>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 p-3">
          {ALL_REALTIME_ACTIONS.map((action) => (
            <button
              type="button"
              key={action}
              onClick={() => toggleAction(action)}
              className={clsx(
                'group flex items-center gap-2 rounded-lg border px-2.5 py-2 text-xs transition-all',
                config.allowed_actions.includes(action)
                  ? 'text-ide-text ring-1 ring-ide-accent/15'
                  : 'border-ide-border/80 bg-ide-bg text-ide-muted hover:border-ide-muted hover:text-ide-text'
              )}
            >
              <span
                className={clsx(
                  'w-1.5 h-1.5 rounded-full',
                  config.allowed_actions.includes(action) ? 'bg-ide-accent' : ''
                )}
              />
              <span className="truncate">{t(REALTIME_ACTIVITY_ACTION_LABEL_KEYS[action] || 'realtimeActivity.actions.updated')}</span>
            </button>
          ))}
        </div>
      </div>

      <div className="mt-4 flex justify-end">
        <button onClick={() => void handleSave()} disabled={saving} className="btn-primary flex items-center gap-2">
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
          <span>{t('common.save')}</span>
        </button>
      </div>
    </div>
  )
}

export default RealtimeConnectorPanel
