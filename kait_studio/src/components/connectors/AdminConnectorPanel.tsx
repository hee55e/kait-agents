import { useMemo, useState } from 'react'
import { Loader2, Play, RefreshCw, ShieldCheck } from 'lucide-react'
import clsx from 'clsx'
import apiClient from '../../api/client'
import { useTranslation } from '../../locales'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'

type AdminAction =
  | 'runtime_refresh'
  | 'process_restart'
  | 'restart_status'
  | 'emergency_stop_all'
  | 'resume_messenger_ingress'

const DEFAULT_ACTION_INPUTS: Record<AdminAction, Record<string, unknown>> = {
  runtime_refresh: {
    action: 'runtime_refresh',
    runtime: { sync_context_filters: true },
  },
  process_restart: {
    action: 'process_restart',
    runtime: {
      dry_run: true,
      terminate_current: false,
      wait_for_ready: true,
      completion_mode: 'inline',
    },
  },
  restart_status: {
    action: 'restart_status',
    runtime: { operation_id: '' },
  },
  emergency_stop_all: {
    action: 'emergency_stop_all',
    runtime: {
      confirm: 'EMERGENCY_STOP_ALL',
      reason: '',
      pause_messenger_ingress: true,
      cancel_active_executions: true,
      cancel_inprocess_tasks: true,
    },
  },
  resume_messenger_ingress: {
    action: 'resume_messenger_ingress',
    runtime: {},
  },
}

function toPrettyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return '{}'
  }
}

function AdminConnectorPanel({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation()
  const { error, success, clearAll, showError, showSuccess } = useConnectorFeedback()
  const [action, setAction] = useState<AdminAction>('runtime_refresh')
  const [jsonInput, setJsonInput] = useState<string>(toPrettyJson(DEFAULT_ACTION_INPUTS.runtime_refresh))
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<string>('')

  const actionOptions = useMemo(
    () => [
      { value: 'runtime_refresh', label: t('adminConnector.actionOptions.runtimeRefresh') },
      { value: 'process_restart', label: t('adminConnector.actionOptions.processRestart') },
      { value: 'restart_status', label: t('adminConnector.actionOptions.restartStatus') },
      { value: 'emergency_stop_all', label: t('adminConnector.actionOptions.emergencyStopAll') },
      { value: 'resume_messenger_ingress', label: t('adminConnector.actionOptions.resumeMessengerIngress') },
    ] as const,
    [t]
  )

  const handleActionChange = (nextAction: AdminAction) => {
    setAction(nextAction)
    setJsonInput(toPrettyJson(DEFAULT_ACTION_INPUTS[nextAction]))
  }

  const handleReset = () => {
    setJsonInput(toPrettyJson(DEFAULT_ACTION_INPUTS[action]))
  }

  const handleExecute = async () => {
    clearAll()
    let parsedInput: Record<string, unknown>

    try {
      const parsed = JSON.parse(jsonInput)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        showError(t('adminConnector.messages.invalidJson'))
        return
      }
      parsedInput = parsed as Record<string, unknown>
    } catch {
      showError(t('adminConnector.messages.invalidJson'))
      return
    }

    if (parsedInput.action !== action) {
      showError(t('adminConnector.messages.actionMismatch'))
      return
    }

    try {
      setRunning(true)
      const response = await apiClient.executeUtcpTool('admin', parsedInput)
      setResult(toPrettyJson(response))

      if (response.success) {
        showSuccess(t('adminConnector.messages.executeSucceeded'))
      } else {
        showError(response.error || t('adminConnector.messages.executeFailed'))
      }
    } catch (err) {
      console.error('Failed to execute admin tool:', err)
      showError(t('adminConnector.messages.executeFailed'))
    } finally {
      setRunning(false)
    }
  }

  return (
    <div className={clsx('settings-section', embedded && 'pt-0')}>
      {!embedded && (
        <div className="settings-section-header">
          <div className="settings-section-icon settings-section-icon--blue">
            <ShieldCheck size={18} />
          </div>
          <div className="flex-1">
            <div className="settings-section-title">{t('adminConnector.title')}</div>
            <div className="settings-section-subtitle">{t('adminConnector.subtitle')}</div>
          </div>
        </div>
      )}

      <ConnectorStatusToast error={error} success={success} />

      <div className="settings-group mb-4">
        <div className="settings-row">
          <div className="settings-row-content">
            <div className="settings-row-title">{t('adminConnector.fields.action')}</div>
            <div className="settings-row-subtitle">{t('adminConnector.fields.actionHelp')}</div>
          </div>
          <select
            className="settings-select min-w-[240px]"
            value={action}
            onChange={(e) => handleActionChange(e.target.value as AdminAction)}
          >
            {actionOptions.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label">{t('adminConnector.fields.inputJson')}</div>
        <textarea
          value={jsonInput}
          onChange={(e) => setJsonInput(e.target.value)}
          className="settings-input w-full min-h-[220px] font-mono text-xs"
          spellCheck={false}
        />
        <div className="mt-3 flex items-center justify-end gap-2">
          <button
            type="button"
            className="btn-secondary flex items-center gap-2"
            onClick={handleReset}
            disabled={running}
          >
            <RefreshCw size={14} />
            <span>{t('adminConnector.actions.resetTemplate')}</span>
          </button>
          <button
            type="button"
            className="btn-primary flex items-center gap-2"
            onClick={() => void handleExecute()}
            disabled={running}
          >
            {running ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
            <span>{t('adminConnector.actions.execute')}</span>
          </button>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-label">{t('adminConnector.fields.result')}</div>
        <pre className="settings-input w-full min-h-[160px] text-xs font-mono whitespace-pre-wrap break-all">
          {result || t('adminConnector.fields.resultEmpty')}
        </pre>
      </div>
    </div>
  )
}

export default AdminConnectorPanel
