import { useMemo, useState, type ChangeEvent } from 'react'
import { X, Key, ExternalLink, Loader2, Info, CheckCircle, AlertTriangle } from 'lucide-react'
import apiClient from '../../api/client'
import type { ConnectorTokenResponse } from '../../api/integrationOps.contract'
import { ConnectorErrorAlert } from './shared/ConnectorErrorAlert'
import { getConnectorApiErrorMessage } from './shared/apiError'

import {
  isLegacyXbrushRunMcpConnector,
  isXbrushProviderConnector,
} from './shared/providerGrouping'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'

import { useTranslation, type TranslationKey } from '../../locales'

/**
 * ConnectorTokenModal Types
 */
interface Connector {
  connector_id?: string
  id?: string
  connector_name?: string
  display_name?: string
  token_env?: string
  metadata?: Record<string, unknown>

  auth_purpose?: 'personal_access_token' | 'api_key' | 'api_token' | 'bot_connection'
  [key: string]: unknown
}

interface ConnectorTokenModalProps {
  connector: Connector
  onClose: () => void
  onConnected: (receipt: ConnectorTokenResponse) => void | Promise<void>
}

const DEFAULT_TOKEN_SETUP_INSTRUCTIONS = '1. Generate an API token in the service developer console.\n2. Copy the token.'
const DEFAULT_TOKEN_LABEL = 'API Token'

interface RuntimeEnvField {
  env: string
  label?: string
  placeholder?: string
  default?: string
  required?: boolean
}

function getMetadataString(metadata: Record<string, unknown> | undefined, key: string): string | null {
  const value = metadata?.[key]
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function getMetadataBoolean(metadata: Record<string, unknown> | undefined, key: string): boolean {
  return metadata?.[key] === true
}

function getRuntimeEnvFields(metadata: Record<string, unknown> | undefined): RuntimeEnvField[] {
  const rawFields = metadata?.runtime_env_fields
  if (!Array.isArray(rawFields)) return []

  return rawFields
    .map((raw): RuntimeEnvField | null => {
      if (!raw || typeof raw !== 'object') return null
      const field = raw as Record<string, unknown>
      const env = typeof field.env === 'string' ? field.env.trim() : ''
      if (!env) return null
      return {
        env,
        label: typeof field.label === 'string' ? field.label : undefined,
        placeholder: typeof field.placeholder === 'string' ? field.placeholder : undefined,
        default: typeof field.default === 'string' ? field.default : undefined,
        required: field.required === true,
      }
    })
    .filter((field): field is RuntimeEnvField => Boolean(field))
}

type TokenReceiptTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string

function describeToolRegistration(
  receipt: ConnectorTokenResponse | null,
  t: TokenReceiptTranslator,
  includeProviderVerificationBoundary = true,
): string {
  const registration = receipt?.tool_registration
  const verificationBoundary = includeProviderVerificationBoundary
    ? ` ${t('connectorToken.receipt.verificationNotEstablished')}`
    : ''
  if (!registration) {
    return `${t('connectorToken.receipt.credentialSaved')} ${t('connectorToken.receipt.registrationMissing')}${verificationBoundary}`
  }

  const status = String(registration.status || 'unknown')
  const registeredCount = Number(registration.registered_count || 0)
  const discoveredCount = Number(registration.discovered_count || 0)

  if (status === 'registered') {
    return `${t('connectorToken.receipt.credentialSaved')} ${t('connectorToken.receipt.toolsRegistered', { count: registeredCount })}${verificationBoundary}`
  }
  if (status === 'up_to_date') {
    const registrationSummary = discoveredCount > 0
      ? t('connectorToken.receipt.toolsAlreadyRegistered', { count: discoveredCount })
      : t('connectorToken.receipt.noNewTools')
    return `${t('connectorToken.receipt.credentialSaved')} ${registrationSummary}${verificationBoundary}`
  }
  if (status === 'skipped') {
    const reason = registration.reason ? ` (${registration.reason})` : ''
    return `${t('connectorToken.receipt.credentialSaved')} ${t('connectorToken.receipt.registrationSkipped')}${reason}.${verificationBoundary}`
  }
  if (status === 'error') {
    const failure = registration.error
      ? t('connectorToken.receipt.registrationFailedDetail', { error: registration.error })
      : t('connectorToken.receipt.registrationFailed')
    return `${t('connectorToken.receipt.credentialSaved')} ${failure}${verificationBoundary}`
  }

  return `${t('connectorToken.receipt.credentialSaved')} ${t('connectorToken.receipt.registrationStatus', { status })}${verificationBoundary}`
}

/**
 * ConnectorTokenModal
 * API token input modal for token-based connectors.
 *
 * Displayed for connectors with `auth_type: "token"` (Notion, Slack, etc.).
 */
function ConnectorTokenModal({ connector, onClose, onConnected }: ConnectorTokenModalProps) {

  const { t } = useTranslation()
  const [token, setToken] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [progressMessage, setProgressMessage] = useState<string | null>(null)
  const [saveResult, setSaveResult] = useState<ConnectorTokenResponse | null>(null)
  const [showHelp, setShowHelp] = useState(false)

  const connectorId = connector.connector_id || connector.id || ''
  const connectorName = connector.connector_name || connector.display_name || ''

  const isXbrushTokenSurface = isXbrushProviderConnector({
    id: connectorId,
    metadata: connector.metadata,
  })

  const isLegacyXbrushRunMcpSurface = isLegacyXbrushRunMcpConnector({
    id: connectorId,
    metadata: connector.metadata,
  })
  const isCredentialSavedUnverified = Boolean(saveResult && isXbrushTokenSurface)

  const metadata = connector.metadata

  const purposeCredentialLabel = connector.auth_purpose === 'personal_access_token'
    ? t('connectors.authPurpose.personalAccessToken')
    : connector.auth_purpose === 'api_key'
      ? t('connectors.authPurpose.apiKey')
      : connector.auth_purpose === 'bot_connection'
        ? t('connectors.authPurpose.botConnection')
        : connector.auth_purpose === 'api_token'
          ? t('connectors.authPurpose.apiToken')
          : null
  const setupGuideUrl = getMetadataString(metadata, 'token_setup_guide_url') || null
  const setupInstructions = getMetadataString(metadata, 'token_setup_instructions') || DEFAULT_TOKEN_SETUP_INSTRUCTIONS
  const tokenLabel = getMetadataString(metadata, 'token_label') || purposeCredentialLabel || DEFAULT_TOKEN_LABEL
  const tokenPlaceholder = getMetadataString(metadata, 'token_placeholder') || `Enter ${tokenLabel}`
  const tokenInputMultiline = getMetadataBoolean(metadata, 'token_input_multiline')
  const runtimeEnvFields = useMemo(() => getRuntimeEnvFields(metadata), [metadata])
  const [runtimeEnvValues, setRuntimeEnvValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(runtimeEnvFields.map((field) => [field.env, field.default || '']))
  )
  const overlayDismiss = useOverlayDismissGuard(onClose)

  const handleSave = async () => {
    if (!token.trim()) {
      setError(t('connectorToken.form.requiredError', { credential: tokenLabel }))
      return
    }

    const runtimeEnvOverrides: Record<string, string> = {}
    for (const field of runtimeEnvFields) {
      const value = (runtimeEnvValues[field.env] || '').trim()
      if (field.required && !value) {
        setError(`Please enter ${field.label || field.env}.`)
        return
      }
      if (value) runtimeEnvOverrides[field.env] = value
    }

    setSaving(true)
    setError(null)
    setSaveResult(null)
    setProgressMessage(t('connectorToken.form.saving', { name: connectorName || connectorId }))

    try {
      console.info('[ConnectorTokenModal] saving token', { connectorId })
      const receipt = await apiClient.setConnectorToken(connectorId, token.trim(), runtimeEnvOverrides)
      setSaveResult(receipt)
      const receiptSummary = describeToolRegistration(receipt, t, !isLegacyXbrushRunMcpSurface)
      setProgressMessage(receiptSummary)
      console.info('[ConnectorTokenModal] token saved, refreshing connector state', {
        connectorId,
        status: receipt.status,
        toolRegistration: receipt.tool_registration,
      })

      await onConnected(receipt)
      setProgressMessage(`${receiptSummary} ${t('connectorToken.receipt.stateRefreshed')}`)
    } catch (err) {
      console.error('[ConnectorTokenModal] connector token flow failed:', err)
      setError(getConnectorApiErrorMessage(err, t('connectorToken.form.saveFailed')))
      setProgressMessage(null)
      setSaveResult(null)
    } finally {
      setSaving(false)
    }
  }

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

      {/* Modal */}
      <div className="modal-surface-solid modal-product-opaque relative flex w-[500px] max-h-[80vh] flex-col overflow-hidden rounded-xl">
        {/* Header */}
        <div className="surface-divider-bottom flex items-center justify-between px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-lg flex items-center justify-center">
              <Key size={20} className="text-ide-accent" />
            </div>
            <div>
              <h3 className="text-lg font-semibold text-ide-text">
                {t('connectorToken.form.title', { name: connectorName })}
              </h3>
              <p className="text-xs text-ide-muted">{tokenLabel}</p>
            </div>
          </div>
          <button onClick={onClose} className="btn-icon" disabled={saving}>
            <X size={20} />
          </button>
        </div>

        {/* Content */}
        <div className="min-h-0 overflow-y-auto p-6 space-y-4">
          {/* Info message */}
          <div className="label-surface flex items-start gap-3 p-3 border rounded-lg">
            <Info size={18} className="text-ide-accent mt-0.5 flex-shrink-0" />
            <div className="text-sm text-ide-text">
              <p className="font-medium">{t('connectorToken.form.requiredTitle', { credential: tokenLabel })}</p>
              <p className="text-ide-muted mt-1">
                {t('connectorToken.form.requiredDescription', { credential: tokenLabel })}
              </p>
            </div>
          </div>

          {/* Error / progress / receipt messages */}
          <ConnectorErrorAlert message={error} />

          {progressMessage && !error && (
            <div className={`flex items-start gap-3 rounded-lg border p-3 ${saveResult?.tool_registration?.status === 'error' || isCredentialSavedUnverified ? 'border-amber-400/30 bg-amber-400/10 text-amber-100' : 'border-ide-success/25 bg-ide-success/10 text-ide-text'}`}>
              {saveResult?.tool_registration?.status === 'error' || isCredentialSavedUnverified ? (
                <AlertTriangle size={18} className="mt-0.5 flex-shrink-0 text-amber-300" />
              ) : saving ? (
                <Loader2 size={18} className="mt-0.5 flex-shrink-0 animate-spin text-ide-accent" />
              ) : (
                <CheckCircle size={18} className="mt-0.5 flex-shrink-0 text-ide-success" />
              )}
              <div className="min-w-0 text-sm">
                <p className="font-medium">{progressMessage}</p>
                {saveResult?.tool_registration?.tool_names && saveResult.tool_registration.tool_names.length > 0 && (
                  <p className="mt-1 truncate text-xs text-ide-muted">
                    Tools: {saveResult.tool_registration.tool_names.join(', ')}
                  </p>
                )}
              </div>
            </div>
          )}

          {/* Token input */}
          <div className="space-y-2">
            <label className="block text-sm font-medium text-ide-text">
              {tokenLabel}
              {connector.token_env && (
                <span className="ml-2 text-xs text-ide-muted font-normal">
                  ({connector.token_env})
                </span>
              )}
            </label>
            {tokenInputMultiline ? (
              <textarea
                value={token}
                onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setToken(e.target.value)}
                placeholder={tokenPlaceholder}
                className="min-h-[180px] w-full resize-y px-3 py-2 bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder:text-ide-muted focus:outline-none focus:ring-2 font-mono text-xs"
                disabled={saving}
                spellCheck={false}
              />
            ) : (
              <input
                type="password"
                value={token}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setToken(e.target.value)}
                placeholder={tokenPlaceholder}
                className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder:text-ide-muted focus:outline-none focus:ring-2 font-mono text-sm"
                disabled={saving}
              />
            )}
          </div>

          {runtimeEnvFields.length > 0 && (
            <div className="space-y-3">
              {runtimeEnvFields.map((field) => (
                <div className="space-y-2" key={field.env}>
                  <label className="block text-sm font-medium text-ide-text">
                    {field.label || field.env}
                    <span className="ml-2 text-xs text-ide-muted font-normal">({field.env})</span>
                    {field.required && <span className="ml-1 text-xs text-red-400">*</span>}
                  </label>
                  <input
                    type="text"
                    value={runtimeEnvValues[field.env] || ''}
                    onChange={(e: ChangeEvent<HTMLInputElement>) => {
                      const nextValue = e.target.value
                      setRuntimeEnvValues((current) => ({ ...current, [field.env]: nextValue }))
                    }}
                    placeholder={field.placeholder || field.default || field.env}
                    className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder:text-ide-muted focus:outline-none focus:ring-2 font-mono text-sm"
                    disabled={saving}
                    spellCheck={false}
                  />
                </div>
              ))}
            </div>
          )}

          {/* Setup guide */}
          <div className="pt-2">
            <button
              type="button"
              onClick={() => setShowHelp(!showHelp)}
              className="flex items-center gap-2 text-sm text-ide-accent hover:underline"
              >
                <Info size={14} />
              {t('connectorToken.form.setupGuide')}
            </button>

            {showHelp && (
              <div className="label-surface surface-outline mt-3 p-3 rounded-lg">
                <pre className="text-xs text-ide-muted whitespace-pre-wrap">
                  {setupInstructions}
                </pre>
                {setupGuideUrl && (
                  <a
                    href={setupGuideUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 mt-3 text-sm text-ide-accent hover:underline"
                  >
                    <ExternalLink size={14} />
                    {t('connectorToken.form.openDeveloperConsole')}
                  </a>
                )}
              </div>
            )}
          </div>

          {/* Security note */}
          <p className="label-surface rounded-lg px-3 py-2 text-xs text-ide-muted">
            {t('connectorToken.form.security')}
          </p>
        </div>

        {/* Footer */}
        <div className="surface-divider-top flex items-center justify-end gap-3 px-6 py-4">
          <button
            onClick={onClose}
            disabled={saving}
            className="px-4 py-2 text-sm text-ide-muted hover:text-ide-text transition-colors"
          >
            {t('connectorToken.form.cancel')}
          </button>
          {saveResult && !saving ? (
            <button
              onClick={onClose}
              className={isCredentialSavedUnverified
                ? 'px-4 py-2 text-sm font-medium border border-amber-400/35 bg-amber-400/15 text-amber-100 rounded-lg transition-colors flex items-center gap-2'
                : 'px-4 py-2 text-sm font-medium bg-ide-success text-white rounded-lg transition-colors flex items-center gap-2'}
            >
              {isCredentialSavedUnverified ? <AlertTriangle size={14} /> : <CheckCircle size={14} />}
              {t('connectorToken.form.done')}
            </button>
          ) : (
            <button
              onClick={handleSave}
              disabled={saving || !token.trim()}
              className="px-4 py-2 text-sm font-medium bg-ide-accent text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
            >
              {saving ? (
                <>
                  <Loader2 size={14} className="animate-spin" />
                  {t('connectorToken.form.connecting')}
                </>
              ) : (
                <>
                  <Key size={14} />
                  {t('connectorToken.form.connect')}
                </>
              )}
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

export default ConnectorTokenModal
