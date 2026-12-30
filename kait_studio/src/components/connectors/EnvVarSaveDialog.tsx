import { useState, type ChangeEvent } from 'react'
import { X, Save, Loader2, Check, Copy, Variable } from 'lucide-react'
import apiClient from '../../api/client'
import { useTimeout } from '../../hooks/useTimeout'
import { ConnectorErrorAlert } from './shared/ConnectorErrorAlert'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'
import { useTranslation } from '../../locales'

/**
 * EnvVarSaveDialog Types
 */
interface Connector {
  connector_id: string
  connector_name: string
  token_env?: string
  [key: string]: unknown
}

interface EnvVarSaveDialogProps {
  connector: Connector
  onClose: () => void
  onSaved?: (result: unknown) => void
}

/**
 * Suggested environment variable names by connector.
 */
const SUGGESTED_ENV_NAMES: Record<string, string> = {
  google_drive: 'GOOGLE_DRIVE_TOKEN',
  github: 'GITHUB_TOKEN',
  slack: 'SLACK_BOT_TOKEN',
  notion: 'NOTION_API_KEY',
  discord: 'DISCORD_TOKEN',
  trello: 'TRELLO_TOKEN',
  microsoft_outlook: 'OUTLOOK_TOKEN',
  dropbox: 'DROPBOX_TOKEN',
  zoom: 'ZOOM_TOKEN',
  asana: 'ASANA_TOKEN',
}

/**
 * EnvVarSaveDialog
 * Dialog that suggests saving token as an environment variable after OAuth success.
 */
function EnvVarSaveDialog({ connector, onClose, onSaved }: EnvVarSaveDialogProps) {
  const { t } = useTranslation()
  const suggestedName = connector.token_env ||
    SUGGESTED_ENV_NAMES[connector.connector_id] ||
    `${connector.connector_id.toUpperCase().replace(/-/g, '_')}_TOKEN`
  const usageSnippet = '${env.XXX}'

  const [envVarName, setEnvVarName] = useState(suggestedName)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState(false)
  const [copied, setCopied] = useState(false)
  const { set: scheduleClose } = useTimeout()
  const { set: scheduleCopyReset } = useTimeout()

  const handleSave = async () => {
    if (!envVarName.trim()) {
      setError(t('envVarSaveDialog.errors.nameRequired'))
      return
    }

    // Validate env var name.
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(envVarName)) {
      setError(t('envVarSaveDialog.errors.invalidName'))
      return
    }

    setSaving(true)
    setError(null)

    try {
      const result = await apiClient.saveConnectorTokenToEnv(connector.connector_id, envVarName.trim())
      setSuccess(true)

      // Close after a short delay.
      scheduleClose(() => {
        onSaved?.(result)
        onClose()
      }, 1500)
    } catch (err) {
      console.error('Failed to save token to env:', err)
      setError(getConnectorApiErrorMessage(err, t('envVarSaveDialog.errors.saveFailed')))
    } finally {
      setSaving(false)
    }
  }

  const handleCopyUsage = async () => {
    try {
      await navigator.clipboard.writeText(`\${env.${envVarName}}`)
      setError(null)
      setCopied(true)
      scheduleCopyReset(() => setCopied(false), 2000)
    } catch (err) {
      console.error('Failed to copy usage snippet:', err)
      setError(t('envVarSaveDialog.errors.copyFailed'))
    }
  }

  const handleSkip = () => {
    onClose()
  }
  const overlayDismiss = useOverlayDismissGuard(handleSkip)

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 text-ide-text"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* Backdrop */}
      <div
        className="modal-backdrop-heavy"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* Dialog */}
      <div className="modal-surface-solid modal-product-opaque relative flex w-[450px] max-h-[80vh] flex-col overflow-hidden rounded-xl">
        {/* Header */}
        <div className="surface-divider-bottom flex items-center justify-between px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-lg flex items-center justify-center">
              <Variable size={20} className="text-ide-accent" />
            </div>
            <div>
              <h3 className="text-lg font-semibold text-ide-text">
                {t('envVarSaveDialog.title')}
              </h3>
              <p className="text-xs text-ide-muted">{connector.connector_name}</p>
            </div>
          </div>
          <button onClick={handleSkip} className="btn-icon" disabled={saving}>
            <X size={20} />
          </button>
        </div>

        {/* Content */}
        <div className="min-h-0 overflow-y-auto p-6 space-y-4">
          {/* Success state */}
          {success ? (
            <div className="flex flex-col items-center justify-center py-6">
              <div className="w-12 h-12 rounded-full flex items-center justify-center mb-3">
                <Check size={24} className="text-ide-success" />
              </div>
              <p className="text-ide-text font-medium">{t('envVarSaveDialog.success.title')}</p>
              <p className="text-sm text-ide-muted mt-1">
                {t('envVarSaveDialog.success.description')}
              </p>
            </div>
          ) : (
            <>
              {/* Info message */}
              <div className="label-surface rounded-lg px-3 py-2 text-sm text-ide-muted">
                <p>
                  {t('envVarSaveDialog.info.prefix')}{' '}
                  <code className="label-surface rounded px-1.5 py-0.5 text-ide-accent">{usageSnippet}</code>{' '}
                  {t('envVarSaveDialog.info.suffix')}
                </p>
              </div>

              {/* Error message */}
              <ConnectorErrorAlert message={error} />

              {/* Environment variable name input */}
              <div className="space-y-2">
                <label className="block text-sm font-medium text-ide-text">
                  {t('envVarSaveDialog.labels.envVarName')}
                </label>
                <input
                  type="text"
                  value={envVarName}
                  onChange={(e: ChangeEvent<HTMLInputElement>) => setEnvVarName(e.target.value.toUpperCase())}
                  placeholder={t('envVarSaveDialog.placeholders.envVarName')}
                  className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder:text-ide-muted focus:outline-none focus:ring-2 font-mono"
                  disabled={saving}
                />
              </div>

              {/* Usage preview */}
              <div className="space-y-2">
                <label className="block text-sm font-medium text-ide-text">
                  {t('envVarSaveDialog.labels.usage')}
                </label>
                <div className="flex items-center gap-2">
                  <code className="label-surface surface-outline flex-1 px-3 py-2 rounded-lg text-sm text-ide-accent font-mono">
                    {`\${env.${envVarName || 'CONNECTOR_TOKEN'}}`}
                  </code>
                  <button
                    type="button"
                    onClick={handleCopyUsage}
                    className="btn-icon"
                    title={t('envVarSaveDialog.actions.copy')}
                  >
                    {copied ? <Check size={16} className="text-ide-success" /> : <Copy size={16} />}
                  </button>
                </div>
                <p className="text-xs text-ide-muted">
                  {t('envVarSaveDialog.info.usageHint')}
                </p>
              </div>
            </>
          )}
        </div>

        {/* Footer */}
        {!success && (
          <div className="surface-divider-top flex items-center justify-between px-6 py-4">
            <button
              onClick={handleSkip}
              disabled={saving}
              className="text-sm text-ide-muted hover:text-ide-text transition-colors"
            >
              {t('envVarSaveDialog.actions.skip')}
            </button>
            <button
              onClick={handleSave}
              disabled={saving || !envVarName.trim()}
              className="px-4 py-2 text-sm font-medium bg-ide-accent text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
            >
              {saving ? (
                <>
                  <Loader2 size={14} className="animate-spin" />
                  {t('envVarSaveDialog.actions.saving')}
                </>
              ) : (
                <>
                  <Save size={14} />
                  {t('envVarSaveDialog.actions.save')}
                </>
              )}
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

export default EnvVarSaveDialog
