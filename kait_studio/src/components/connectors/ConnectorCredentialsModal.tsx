import { useEffect, useState, type ChangeEvent } from 'react'
import { X, Key, ExternalLink, AlertCircle, Loader2, Info } from 'lucide-react'
import apiClient, { type ConnectorCredentialField } from '../../api/client'
import { ConnectorErrorAlert } from './shared/ConnectorErrorAlert'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'

import { useTranslation } from '../../locales'
import type { AuthPresentationItem } from './authPresentation'

/**
 * ConnectorCredentialsModal Types
 */
interface Connector {
  connector_id: string
  connector_name: string
  auth_mode?: string
  client_id_env?: string
  client_secret_env?: string
  redirect_uri_env?: string
  has_user_credentials?: boolean
  has_server_credentials?: boolean
  metadata?: Record<string, unknown>
  credential_fields?: ConnectorCredentialField[]

  auth_item?: AuthPresentationItem
  [key: string]: unknown
}

interface ConnectorCredentialsModalProps {
  connector: Connector
  onClose: () => void
  onSaved: () => void | Promise<void>
  onDeleted?: () => void | Promise<void>
}

interface ConnectorSetupUrl {
  label: string
  url: string
}

interface ConnectorRedirectRequirements {
  callbackPath?: string
  requiresHttpsRedirect?: boolean
  localhostAllowed?: boolean
  exactMatchRequired?: boolean
  notes: string[]
}

interface ConnectorOnboardingGuide {
  instructions: string[]
  setupUrls: ConnectorSetupUrl[]
  redirectRequirements: ConnectorRedirectRequirements | null
}

function getRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function getString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function getBoolean(value: unknown): boolean | undefined {
  return typeof value === 'boolean' ? value : undefined
}

function normalizeStringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(getString).filter((item): item is string => Boolean(item))
  const single = getString(value)
  return single ? single.split('\n').map((line) => line.trim()).filter(Boolean) : []
}

function normalizeSetupUrls(value: unknown): ConnectorSetupUrl[] {
  if (Array.isArray(value)) {
    return value.flatMap((item) => normalizeSetupUrls(item))
  }

  const directUrl = getString(value)
  if (directUrl) return [{ label: 'Open developer console', url: directUrl }]

  const record = getRecord(value)
  if (!record) return []

  const urls: ConnectorSetupUrl[] = []
  for (const [key, rawUrl] of Object.entries(record)) {
    const url = getString(rawUrl)
    if (!url) continue
    const label = key
      .replace(/_url$/i, '')
      .replace(/_/g, ' ')
      .replace(/\b\w/g, (char) => char.toUpperCase())
    urls.push({ label: label || 'Open link', url })
  }
  return urls
}


export function isTypedDirectCredentialsAuthMode(mode: string | undefined): boolean {
  return mode === 'static_credential_pair' || mode === 'coupang_hmac'
}


export function resolveCredentialFields(connector: Connector): ConnectorCredentialField[] {
  const metadata = getRecord(connector.metadata)
  const candidates = Array.isArray(connector.credential_fields)
    ? connector.credential_fields
    : Array.isArray(metadata?.credential_fields)
      ? metadata.credential_fields
      : []

  return candidates.flatMap((value) => {
    const field = getRecord(value)
    const key = getString(field?.key)
    const label = getString(field?.label)
    if (!key || !label) return []
    return [{
      key,
      label,
      env: getString(field?.env) || '',
      input_type: getString(field?.input_type) || (getBoolean(field?.secret) ? 'password' : 'text'),
      required: getBoolean(field?.required) ?? true,
      secret: getBoolean(field?.secret) ?? false,
      help_text: getString(field?.help_text) || '',
    }]
  })
}

export function resolveOAuthOnboardingGuide(connector: Connector): ConnectorOnboardingGuide {
  const metadata = getRecord(connector.metadata)
  const oauthSetup = getRecord(metadata?.oauth_setup)
  const redirectRequirements = getRecord(oauthSetup?.redirect_requirements)

  const instructions = normalizeStringList(oauthSetup?.instructions)
  const notes = normalizeStringList(redirectRequirements?.notes)
  const setupUrls = normalizeSetupUrls(oauthSetup?.setup_urls)
  const legacyGuideUrl = getString(metadata?.oauth_guide_url) || getString(metadata?.documentation_url) || getString(metadata?.official_url)
  if (legacyGuideUrl && !setupUrls.some((entry) => entry.url === legacyGuideUrl)) {
    setupUrls.push({ label: 'Open OAuth documentation', url: legacyGuideUrl })
  }

  const callbackPath = getString(oauthSetup?.callback_path) || getString(redirectRequirements?.callback_path) || null
  const hasRedirectRequirements = Boolean(
    callbackPath ||
    redirectRequirements ||
    typeof connector.redirect_uri_env === 'string'
  )

  const isAkskConnector = connector.auth_mode === 'aksk_jwt'
  const fallbackInstructions = isAkskConnector ? [
    'Open the provider developer console or API key settings.',
    'Create or copy an access key and matching secret key.',
    'Paste only the key values into KAIT; never paste unrelated account secrets.',
  ] : [
    'Create an OAuth application in the service developer console.',
    'Configure the callback URL required by your KAIT deployment.',
    'Copy the client ID and client secret into the fields below.',
  ]

  return {
    instructions: instructions.length > 0 ? instructions : fallbackInstructions,
    setupUrls,
    redirectRequirements: hasRedirectRequirements ? {
      callbackPath: callbackPath || undefined,
      requiresHttpsRedirect: getBoolean(redirectRequirements?.requires_https_redirect),
      localhostAllowed: getBoolean(redirectRequirements?.localhost_allowed),
      exactMatchRequired: getBoolean(redirectRequirements?.exact_match_required),
      notes,
    } : null,
  }
}

/**
 * ConnectorCredentialsModal
 * OAuth client credentials input modal.
 *
 * Shown when API returns 428 Precondition Required.
 */
function ConnectorCredentialsModal({ connector, onClose, onSaved, onDeleted }: ConnectorCredentialsModalProps) {

  const { t } = useTranslation()
  const [clientId, setClientId] = useState('')
  const [clientSecret, setClientSecret] = useState('')
  const [redirectUri, setRedirectUri] = useState('')
  const [credentialValues, setCredentialValues] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showHelp, setShowHelp] = useState(false)
  const [hasSavedUserCredentials, setHasSavedUserCredentials] = useState(Boolean(connector.has_user_credentials))

  useEffect(() => {
    setHasSavedUserCredentials(Boolean(connector.has_user_credentials))
    setCredentialValues({})
  }, [connector.has_user_credentials, connector.connector_id])

  const onboardingGuide = resolveOAuthOnboardingGuide(connector)
  const isAkskConnector = connector.auth_mode === 'aksk_jwt' || connector.connector_id === 'kling'
  const isTypedDirectCredentials = isTypedDirectCredentialsAuthMode(connector.auth_mode)

  const isOwnOAuthApp = connector.auth_item?.purpose === 'own_oauth_app' || (!isTypedDirectCredentials && !isAkskConnector)
  const credentialFields = resolveCredentialFields(connector)
  const primaryLabel = isAkskConnector ? 'Access Key' : 'Client ID'
  const secondaryLabel = isAkskConnector ? 'Secret Key' : 'Client Secret'
  const callbackPathHint = onboardingGuide.redirectRequirements?.callbackPath || '/api/v1/connectors/auth/universal-callback'
  const redirectUriPlaceholder = `https://your-domain${callbackPathHint.startsWith('/') ? callbackPathHint : `/${callbackPathHint}`}`
  const overlayDismiss = useOverlayDismissGuard(onClose)

  const handleSave = async () => {
    if (isTypedDirectCredentials) {
      if (credentialFields.length === 0) {
        setError(t('connectorCredentials.fieldsUnavailable'))
        return
      }
      const missingField = credentialFields.find(
        (field) => field.required && !credentialValues[field.key]?.trim()
      )
      if (missingField) {
        setError(t('connectorCredentials.fieldRequired', { field: missingField.label }))
        return
      }
    } else {
      if (!clientId.trim() || !clientSecret.trim()) {
        setError(t('connectorCredentials.pairRequired', { primary: primaryLabel, secondary: secondaryLabel }))
        return
      }
      if (connector.redirect_uri_env && !redirectUri.trim()) {
        setError(t('connectorCredentials.redirectRequired', { env: connector.redirect_uri_env }))
        return
      }
    }

    setSaving(true)
    setError(null)

    try {
      if (isTypedDirectCredentials) {
        const credentials = Object.fromEntries(
          credentialFields.flatMap((field) => {
            const value = credentialValues[field.key]?.trim()
            return value ? [[field.key, value]] : []
          })
        )
        await apiClient.setConnectorStaticCredentials(connector.connector_id, credentials)
      } else {
        await apiClient.setConnectorCredentials(connector.connector_id, {
          client_id: clientId.trim(),
          client_secret: clientSecret.trim(),
          ...(connector.redirect_uri_env ? { redirect_uri: redirectUri.trim() } : {}),
        })
      }

      await onSaved()
    } catch (err) {
      console.error('Failed to save credentials:', err)
      setError(getConnectorApiErrorMessage(err, t('connectorCredentials.saveFailed')))
    } finally {
      setSaving(false)
    }
  }

  const handleDeleteSavedCredentials = async () => {
    setDeleting(true)
    setError(null)
    try {
      await apiClient.deleteConnectorCredentials(connector.connector_id)
      setHasSavedUserCredentials(false)
      if (onDeleted) {
        await onDeleted()
      } else {
        await onSaved()
      }
    } catch (err) {
      console.error('Failed to delete saved credentials:', err)
      setError(getConnectorApiErrorMessage(err, t('connectorCredentials.deleteFailed')))
    } finally {
      setDeleting(false)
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
              <Key size={20} className="text-ide-warning" />
            </div>
            <div>
              <h3 className="text-lg font-semibold text-ide-text">
                {t(isOwnOAuthApp ? 'connectorCredentials.titleOwnOAuthApp' : 'connectorCredentials.titleCredentials', {
                  name: connector.connector_name,
                })}
              </h3>
              <p className="text-xs text-ide-muted">
                {t(isOwnOAuthApp ? 'connectorCredentials.subtitleOwnOAuthApp' : 'connectorCredentials.subtitleDirect')}
              </p>
            </div>
          </div>
          <button onClick={onClose} className="btn-icon" disabled={saving || deleting}>
            <X size={20} />
          </button>
        </div>

        {/* Content */}
        <div className="min-h-0 overflow-y-auto p-6 space-y-4">
          {/* Info message */}
          <div className="label-surface flex items-start gap-3 p-3 border rounded-lg">
            <AlertCircle size={18} className="text-ide-warning mt-0.5 flex-shrink-0" />
            <div className="text-sm text-ide-text">
              <p className="font-medium">{t('connectorCredentials.notConfiguredTitle')}</p>
              <p className="text-ide-muted mt-1">
                {t(isOwnOAuthApp
                  ? 'connectorCredentials.notConfiguredOwnOAuthApp'
                  : 'connectorCredentials.notConfiguredDirect')}
              </p>
            </div>
          </div>

          {/* Error message */}
          <ConnectorErrorAlert message={error} />

          {hasSavedUserCredentials && (
            <div className="label-surface flex items-start gap-3 p-3 border rounded-lg">
              <Info size={18} className="text-ide-accent mt-0.5 flex-shrink-0" />
              <div className="text-sm text-ide-text">
                <p className="font-medium">{t('connectorCredentials.savedTitle')}</p>
                <p className="text-ide-muted mt-1">{t('connectorCredentials.savedDescription')}</p>
              </div>
            </div>
          )}

          {isTypedDirectCredentials ? (
            credentialFields.map((field) => (
              <div key={field.key} className="space-y-2">
                <label
                  className="block text-sm font-medium text-ide-text"
                  htmlFor={`connector-credential-${field.key}`}
                >
                  {field.label}
                  {field.env && (
                    <span className="ml-2 text-xs text-ide-muted font-normal">
                      ({field.env})
                    </span>
                  )}
                </label>
                <input
                  id={`connector-credential-${field.key}`}
                  type={field.secret ? 'password' : field.input_type}
                  value={credentialValues[field.key] || ''}
                  onChange={(event: ChangeEvent<HTMLInputElement>) => {
                    const value = event.target.value
                    setCredentialValues((current) => ({ ...current, [field.key]: value }))
                  }}
                  placeholder={`Enter ${field.label}`}
                  className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder:text-ide-muted focus:outline-none focus:ring-2"
                  disabled={saving}
                  required={field.required}
                />
                {field.help_text && (
                  <p className="text-xs text-ide-muted">{field.help_text}</p>
                )}
              </div>
            ))
          ) : (
            <>
              {/* Client ID */}
              <div className="space-y-2">
                <label className="block text-sm font-medium text-ide-text">
                  {primaryLabel}
                  {connector.client_id_env && (
                    <span className="ml-2 text-xs text-ide-muted font-normal">
                      ({connector.client_id_env})
                    </span>
                  )}
                </label>
                <input
                  type="text"
                  value={clientId}
                  onChange={(e: ChangeEvent<HTMLInputElement>) => setClientId(e.target.value)}
                  placeholder={`Enter ${primaryLabel}`}
                  className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder:text-ide-muted focus:outline-none focus:ring-2"
                  disabled={saving}
                />
              </div>

              {/* Client Secret */}
              <div className="space-y-2">
                <label className="block text-sm font-medium text-ide-text">
                  {secondaryLabel}
                  {connector.client_secret_env && (
                    <span className="ml-2 text-xs text-ide-muted font-normal">
                      ({connector.client_secret_env})
                    </span>
                  )}
                </label>
                <input
                  type="password"
                  value={clientSecret}
                  onChange={(e: ChangeEvent<HTMLInputElement>) => setClientSecret(e.target.value)}
                  placeholder={`Enter ${secondaryLabel}`}
                  className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder:text-ide-muted focus:outline-none focus:ring-2"
                  disabled={saving}
                />
              </div>
            </>
          )}

          {!isTypedDirectCredentials && connector.redirect_uri_env && (
            <div className="space-y-2">
              <label className="block text-sm font-medium text-ide-text">
                Redirect URI
                <span className="ml-2 text-xs text-ide-muted font-normal">
                  ({connector.redirect_uri_env})
                </span>
              </label>
              <input
                type="text"
                value={redirectUri}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setRedirectUri(e.target.value)}
                placeholder={redirectUriPlaceholder}
                className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded-lg text-ide-text placeholder:text-ide-muted focus:outline-none focus:ring-2"
                disabled={saving}
              />
              <div className="label-surface space-y-1 rounded-lg px-3 py-2 text-xs text-ide-muted">
                {onboardingGuide.redirectRequirements?.callbackPath && (
                  <p>Callback path: <span className="font-mono">{onboardingGuide.redirectRequirements.callbackPath}</span></p>
                )}
                {onboardingGuide.redirectRequirements?.requiresHttpsRedirect !== undefined && (
                  <p>HTTPS redirect: {onboardingGuide.redirectRequirements.requiresHttpsRedirect ? 'required' : 'not required by this guide'}</p>
                )}
                {onboardingGuide.redirectRequirements?.localhostAllowed !== undefined && (
                  <p>Localhost redirect: {onboardingGuide.redirectRequirements.localhostAllowed ? 'allowed for local development' : 'not allowed'}</p>
                )}
                {onboardingGuide.redirectRequirements?.exactMatchRequired !== undefined && (
                  <p>Provider match: {onboardingGuide.redirectRequirements.exactMatchRequired ? 'exact redirect URI match required' : 'provider may allow registered subpaths'}</p>
                )}
                {onboardingGuide.redirectRequirements?.notes.map((note) => (
                  <p key={note}>{note}</p>
                ))}
                {!onboardingGuide.redirectRequirements && (
                  <p>Must match one Redirect URL configured in provider OAuth settings.</p>
                )}
              </div>
            </div>
          )}

          {/* Setup guide */}
          {!isTypedDirectCredentials && (
            <div className="pt-2">
            <button
              type="button"
              onClick={() => setShowHelp(!showHelp)}
              className="flex items-center gap-2 text-sm text-ide-accent hover:underline"
            >
              <Info size={14} />
              {t('connectorCredentials.setupGuide')}
            </button>

            {showHelp && (
              <div className="label-surface surface-outline mt-3 p-3 rounded-lg">
                <ol className="list-decimal space-y-1 pl-4 text-xs text-ide-muted">
                  {onboardingGuide.instructions.map((instruction) => (
                    <li key={instruction}>{instruction.replace(/^\d+\.\s*/, '')}</li>
                  ))}
                </ol>
                {onboardingGuide.setupUrls.map((entry) => (
                  <a
                    key={`${entry.label}:${entry.url}`}
                    href={entry.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 mt-3 mr-3 text-sm text-ide-accent hover:underline"
                  >
                    <ExternalLink size={14} />
                    {entry.label}
                  </a>
                ))}
              </div>
            )}
            </div>
          )}

          {/* Security note */}
          <p className="label-surface rounded-lg px-3 py-2 text-xs text-ide-muted">
            {t(isOwnOAuthApp
              ? 'connectorCredentials.securityOwnOAuthApp'
              : 'connectorCredentials.securityDirect')}
          </p>
        </div>

        {/* Footer */}
        <div className="surface-divider-top flex items-center justify-end gap-3 px-6 py-4">
          <button
            onClick={onClose}
            disabled={saving || deleting}
            className="px-4 py-2 text-sm text-ide-muted hover:text-ide-text transition-colors"
          >
            {t('connectorCredentials.cancel')}
          </button>
          {hasSavedUserCredentials && (
            <button
              onClick={handleDeleteSavedCredentials}
              disabled={saving || deleting}
              className="label-surface surface-outline px-4 py-2 text-sm font-medium text-ide-text rounded-lg hover:bg-ide-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
            >
              {deleting ? (
                <>
                  <Loader2 size={14} className="animate-spin" />
                  {t('connectorCredentials.deleting')}
                </>
              ) : (
                <>
                  <X size={14} />
                  {t('connectorCredentials.delete')}
                </>
              )}
            </button>
          )}
          <button
            onClick={handleSave}
            disabled={
              saving ||
              deleting ||
              (isTypedDirectCredentials
                ? credentialFields.length === 0 || credentialFields.some(
                    (field) => field.required && !credentialValues[field.key]?.trim()
                  )
                : !clientId.trim() || !clientSecret.trim())
            }
            className="px-4 py-2 text-sm font-medium bg-ide-accent text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2 whitespace-nowrap"
          >
            {saving ? (
              <>
                <Loader2 size={14} className="animate-spin" />
                {t('connectorCredentials.saving')}
              </>
            ) : (
              <>
                <Key size={14} />
                {t(isTypedDirectCredentials ? 'connectorCredentials.save' : 'connectorCredentials.saveAndConnect')}
              </>
            )}
          </button>
        </div>
      </div>
    </div>
  )
}

export default ConnectorCredentialsModal
