import { useEffect, useMemo, useState, type ReactElement } from 'react'
import { Check, Edit3, KeyRound, Loader2, PlugZap, Power, RefreshCw, RotateCw, TerminalSquare, Trash2 } from 'lucide-react'

import apiClient from '../../../api/client'
import { useTranslation, type Locale, type UseTranslationReturn } from '../../../locales'
import { providerLogoFor } from '../../common/providerBranding'
import SettingsSearchField from '../shared/SettingsSearchField'
import type {
  ProviderCredentialApiKey,
  ProviderCredentialOAuthAccount,
  ProviderCredentialOAuthProfile,
  ProviderCredentialProjection,
  ProviderCredentialsResponse,
} from '../../../api/providerCredentials.contract'
import { USER_ENV_CATEGORY } from '../../../api/userEnv.contract'
import { notifyUserEnvChanged } from '../../../stores/envStore'
import {
  startProviderOAuthFlow,
  subscribeProviderOAuthDevicePolling,
  subscribeProviderOAuthRefresh,
  type ProviderOAuthDeviceFlow,
  type ProviderOAuthRefreshEvent,
} from '../../../services/providerOAuthFlow'

interface ProvidersSettingsSectionProps {
  onOpenAdvancedEnv: () => void
  onEnvChanged?: () => void | Promise<void>
  /** Onboarding opens this section to connect any provider (OAuth account or API key). */
  inSignup?: boolean
}

type ProviderFilter = 'accounts' | 'api_keys' | 'all'

interface PendingProviderOAuthDeviceFlow {
  provider: string
  accountId: string
  flow: ProviderOAuthDeviceFlow
  verificationUrl?: string
}

// Provider brand marks come from the shared providerBranding SSOT so the
// settings panel stays consistent with the node and processor editor.

function providerTint(color: string | undefined, alphaHex: string): string {
  const value = (color || '#888888').trim()
  if (/^#[0-9a-fA-F]{6}$/.test(value)) return `${value}${alphaHex}`
  return 'rgba(136,136,136,0.12)'
}

// Provider marks in the reference are the logo itself — no bordered chip, no
// drop shadow, no gradient plate behind it. A 1px border plus an inset
// highlight plus a 3px shadow turned a 30px logo into a raised button, which
// the reference never has. Keep a faint tint so a monochrome mark stays
// legible, and let the logo carry the colour.
function ProviderBrandMark({ provider }: { provider: ProviderCredentialProjection }): ReactElement {
  const color = provider.color || '#888888'
  const Logo = providerLogoFor(provider.base_provider || provider.provider || provider.icon)
  const monogram = provider.display_name?.trim()?.[0]?.toUpperCase() || '?'
  return (
    <span
      className="flex h-8 w-8 shrink-0 items-center justify-center overflow-hidden text-[13px] font-semibold"
      style={{ background: providerTint(color, '26'), color, borderRadius: 8 }}
      aria-hidden
    >
      {Logo ? <Logo size={20} /> : monogram}
    </span>
  )
}

function statusLabel(status: string, t: UseTranslationReturn['t']): string {
  if (status === 'connected') return t('settings.providers.status.connected')
  if (status === 'expired') return t('settings.providers.status.expired')
  if (status === 'reauth_required') return t('settings.providers.status.reauthRequired')
  if (status === 'disabled') return t('settings.providers.status.disabled')
  if (status === 'partially_connected') return t('settings.providers.status.partial')
  return t('settings.providers.status.notConnected')
}

function statusToneClass(status: string): string {
  if (status === 'connected') return 'text-ide-success'
  if (status === 'expired' || status === 'reauth_required') return 'text-ide-warning'
  if (status === 'disabled') return 'text-ide-muted'
  if (status === 'partially_connected') return 'text-ide-accent'
  return 'text-ide-muted'
}

function methodSubtitle(provider: ProviderCredentialProjection, t: UseTranslationReturn['t']): string {
  const bits: string[] = []
  if (provider.oauth_accounts.length > 0) bits.push(t('settings.providers.method.oauthAccount'))
  if (provider.api_keys.length > 0) bits.push(t('settings.providers.method.apiKey'))
  if (provider.default_base_url) bits.push(t('settings.providers.method.baseUrl'))
  return bits.join(' · ') || provider.family
}

function providerMatchesFilter(provider: ProviderCredentialProjection, filter: ProviderFilter): boolean {
  if (filter === 'all') return true
  return provider.groups.includes(filter)
}

function StatusPill({ status }: { status: string }): ReactElement | null {
  const { t } = useTranslation()
  if (status === 'missing' || status === 'not_connected') return null
  return (
    <span className={`inline-flex items-center gap-1 text-[11px] font-medium ${statusToneClass(status)}`}>
      {status === 'connected' ? <Check size={12} /> : null}
      {statusLabel(status, t)}
    </span>
  )
}

function profileStatusLabel(profile: ProviderCredentialOAuthProfile, t: UseTranslationReturn['t']): string {
  if (profile.reauth_required) return t('settings.providers.status.reauthRequired')
  if (profile.enabled === false) return t('settings.providers.status.disabled')
  if (profile.expired) return t('settings.providers.status.expired')
  if (profile.runtime?.status === 'cooldown') return t('settings.providers.status.cooldown')
  if (profile.status && profile.status !== 'healthy' && profile.status !== 'unknown') return profile.status.replaceAll('_', ' ')
  return t('settings.providers.status.ready')
}

function profileStatusClass(profile: ProviderCredentialOAuthProfile): string {
  if (profile.reauth_required || profile.expired || profile.runtime?.status === 'cooldown') return 'text-ide-warning'
  if (profile.enabled === false) return 'text-ide-muted'
  return 'text-ide-success'
}

function formatRuntimeTime(value: string | null | undefined, locale: Locale): string | null {
  if (!value) return null
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return null
  return parsed.toLocaleString(locale)
}

function formatAffinityScopes(scopes: Record<string, number> | undefined): string | null {
  if (!scopes) return null
  const entries = Object.entries(scopes).filter(([, count]) => count > 0)
  if (entries.length === 0) return null
  return entries.map(([scope, count]) => `${scope.replaceAll('_', ' ')} ${count}`).join(' · ')
}

function OAuthProfileRow({ provider, account, profile, onUpdate, onReauth, onDisconnect, busy }: {
  provider: ProviderCredentialProjection
  account: ProviderCredentialOAuthAccount
  profile: ProviderCredentialOAuthProfile
  onUpdate: (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount, profile: ProviderCredentialOAuthProfile, patch: { display_name?: string; enabled?: boolean; priority?: number; note?: string | null }) => void
  onReauth: (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount, profile: ProviderCredentialOAuthProfile) => void
  onDisconnect: (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount, profile: ProviderCredentialOAuthProfile) => void
  busy: boolean
}) {
  const { t, locale } = useTranslation()
  const [editing, setEditing] = useState(false)
  const [displayName, setDisplayName] = useState(profile.display_name || profile.label || profile.id)
  const [note, setNote] = useState(profile.note || '')

  useEffect(() => {
    setDisplayName(profile.display_name || profile.label || profile.id)
    setNote(profile.note || '')
  }, [profile.display_name, profile.id, profile.label, profile.note])

  const saveMetadata = () => {
    const normalizedName = displayName.trim()
    if (!normalizedName) return
    onUpdate(provider, account, profile, { display_name: normalizedName, note: note.trim() || null })
    setEditing(false)
  }

  return (
    <div className="ml-5 rounded-lg border border-ide-border/50 px-3 py-2">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="truncate text-xs font-medium text-ide-text">{profile.display_name || profile.label || profile.id}</span>
            <span className={`text-[10px] font-medium ${profileStatusClass(profile)}`}>{profileStatusLabel(profile, t)}</span>
          </div>
          <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-ide-muted">
            {profile.provider_email ? <span>{profile.provider_email}</span> : null}
            {profile.account_id ? <span>{t('settings.providers.accountId', { value: profile.account_id })}</span> : null}
            <span>{t('settings.providers.priority', { value: profile.priority ?? 0 })}</span>
            {profile.note ? <span className="truncate">{profile.note}</span> : null}

            {profile.runtime?.cooldown_until ? <span>{t('settings.providers.retryAt', { time: formatRuntimeTime(profile.runtime.cooldown_until, locale) || '' })}</span> : null}
          </div>

          {profile.runtime ? (
            <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-ide-muted" aria-label={t('settings.providers.executionHealth', { name: profile.display_name || profile.label || profile.id })}>
              <span>{t('settings.providers.successCount', { count: profile.runtime.success_count })}</span>
              <span>{t('settings.providers.failureCount', { count: profile.runtime.failure_count })}</span>
              {profile.runtime.last_used_at ? <span>{t('settings.providers.lastUsed', { time: formatRuntimeTime(profile.runtime.last_used_at, locale) || '' })}</span> : null}
              {profile.runtime.last_error_code ? <span className="text-ide-warning">{profile.runtime.last_error_code}</span> : null}
            </div>
          ) : null}
          {profile.insights ? (
            <div className="mt-1 rounded-md border px-2 py-1.5 text-[10px] text-ide-muted" aria-label={t('settings.providers.accountInsights', { name: profile.display_name || profile.label || profile.id })}>
              <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                <span>{t('settings.providers.bindingCount', { count: profile.insights.binding_count })}</span>
                <span>{t('settings.providers.affinityCount', { count: profile.insights.active_affinity_count })}</span>
                <span>{t('settings.providers.failoverCount', { count: profile.insights.failover_count })}</span>
                {formatAffinityScopes(profile.insights.affinity_scope_counts) ? <span>{formatAffinityScopes(profile.insights.affinity_scope_counts)}</span> : null}
              </div>
              <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5">
                {profile.insights.last_selected_at ? <span>{t('settings.providers.lastSelected', { time: formatRuntimeTime(profile.insights.last_selected_at, locale) || '' })}</span> : null}
                {profile.insights.last_failover_at ? <span>{t('settings.providers.lastFailover', { time: formatRuntimeTime(profile.insights.last_failover_at, locale) || '' })}</span> : null}
                {profile.insights.last_failover_from_profile_id ? <span>{t('settings.providers.previousAccount', { name: profile.insights.last_failover_from_profile_id })}</span> : null}
              </div>
              {profile.insights.binding_processors.length > 0 ? (
                <div className="mt-0.5 truncate" title={profile.insights.binding_processors.map((item) => `${item.name || item.processor_id} (${item.strategy})`).join(', ')}>
                  {t('settings.providers.processors', { names: profile.insights.binding_processors.map((item) => item.name || item.processor_id).join(', ') })}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
        <div className="flex items-center gap-1">
          <button type="button" className="btn-icon-sm" disabled={busy} onClick={() => setEditing((value) => !value)} aria-expanded={editing} aria-label={t('settings.providers.editMetadataAria', { name: profile.display_name || profile.label || profile.id })} title={t('settings.providers.editMetadata')}><Edit3 size={12} /></button>
          <button type="button" className={`btn-icon-sm ${profile.enabled === false ? 'text-ide-muted' : 'text-ide-success'}`} disabled={busy} onClick={() => onUpdate(provider, account, profile, { enabled: profile.enabled === false })} aria-label={profile.enabled === false ? t('settings.providers.enableAccount') : t('settings.providers.disableAccount')} title={profile.enabled === false ? t('settings.providers.enableAccount') : t('settings.providers.disableAccount')}><Power size={12} /></button>
          <button type="button" className="btn-icon-sm" disabled={busy} onClick={() => onReauth(provider, account, profile)} aria-label={t('settings.providers.reauthenticate')} title={t('settings.providers.reauthenticateShort')}><RotateCw size={12} /></button>
          <button type="button" className="btn-icon-sm hover:text-ide-error" disabled={busy} onClick={() => onDisconnect(provider, account, profile)} aria-label={t('settings.providers.disconnectAccount')} title={t('settings.providers.disconnectAccount')}><Trash2 size={12} /></button>
        </div>
      </div>
      {editing ? (
        <form
          className="mt-2 grid gap-2 rounded-md border border-ide-border/40 p-2"
          aria-label={t('settings.providers.editAccountAria', { name: profile.display_name || profile.label || profile.id })}
          onSubmit={(event) => { event.preventDefault(); saveMetadata() }}
        >
          <label className="grid gap-1 text-[10px] text-ide-muted">
            {t('settings.providers.displayName')}
            <input autoFocus className="input !py-1 text-xs" value={displayName} maxLength={255} onChange={(event) => setDisplayName(event.target.value)} />
          </label>
          <label className="grid gap-1 text-[10px] text-ide-muted">
            {t('settings.providers.note')}
            <input className="input !py-1 text-xs" value={note} maxLength={4000} onChange={(event) => setNote(event.target.value)} />
          </label>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-secondary !px-2 !py-1 text-xs" onClick={() => setEditing(false)}>{t('common.cancel')}</button>
            <button type="submit" className="btn-secondary !px-2 !py-1 text-xs" disabled={busy || !displayName.trim()}>{t('settings.providers.saveAccount')}</button>
          </div>
        </form>
      ) : null}
    </div>
  )
}

function OAuthRow({ provider, account, onStart, onDisconnect, onProfileUpdate, onProfileReauth, onProfileDisconnect, busy }: {
  provider: ProviderCredentialProjection
  account: ProviderCredentialOAuthAccount
  onStart: (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount) => void
  onDisconnect: (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount) => void
  onProfileUpdate: (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount, profile: ProviderCredentialOAuthProfile, patch: { display_name?: string; enabled?: boolean; priority?: number; note?: string | null }) => void
  onProfileReauth: (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount, profile: ProviderCredentialOAuthProfile) => void
  onProfileDisconnect: (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount, profile: ProviderCredentialOAuthProfile) => void
  busy: boolean
}) {
  const { t } = useTranslation()
  const primaryProfile = account.profiles[0]
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-3 rounded-lg px-2.5 py-2 transition-colors">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-sm text-ide-text">
            <PlugZap size={13} className="text-ide-muted shrink-0" />
            <span className="font-medium truncate">{account.label}</span>
            {account.connected ? <StatusPill status="connected" /> : null}
          </div>
          <div className="mt-0.5 pl-[21px] text-xs text-ide-muted truncate">
            {primaryProfile ? t('settings.providers.profileCounts', { available: account.available_profile_count ?? account.profiles.length, total: account.profiles.length }) : account.flow === 'device_code' ? t('settings.providers.deviceSignIn') : t('settings.providers.providerSignIn')}
          </div>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <button type="button" className="btn-secondary !px-3 !py-1.5 text-xs" disabled={busy} onClick={() => onStart(provider, account)}>
            {busy ? <Loader2 size={13} className="animate-spin" /> : account.connected ? t('settings.providers.addAccount') : t('settings.providers.connect')}
          </button>
          {account.connected ? (
            <button type="button" className="btn-icon-sm hover:text-ide-error" disabled={busy} onClick={() => onDisconnect(provider, account)} title={t('settings.providers.disconnectAll')}>
              <Trash2 size={13} />
            </button>
          ) : null}
        </div>
      </div>
      {account.profiles.map((profile) => (
        <OAuthProfileRow key={profile.id} provider={provider} account={account} profile={profile} onUpdate={onProfileUpdate} onReauth={onProfileReauth} onDisconnect={onProfileDisconnect} busy={busy} />
      ))}
    </div>
  )
}

function ApiKeyRow({ provider, apiKey, value, onChange, onSave, onDelete, busy }: {
  provider: ProviderCredentialProjection
  apiKey: ProviderCredentialApiKey
  value: string
  onChange: (key: string, value: string) => void
  onSave: (provider: ProviderCredentialProjection, apiKey: ProviderCredentialApiKey) => void
  onDelete: (apiKey: ProviderCredentialApiKey) => void
  busy: boolean
}) {
  const { t } = useTranslation()
  return (
    <div className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_220px_auto] gap-2 items-center rounded-lg px-2.5 py-2 transition-colors">
      <div className="min-w-0">
        <div className="flex items-center gap-2 text-sm text-ide-text">
          <KeyRound size={13} className="text-ide-muted shrink-0" />
          <span className="font-medium truncate">{apiKey.label}</span>
          {apiKey.present ? (
            <span className="inline-flex items-center gap-1 text-[11px] font-medium text-ide-success">
              <Check size={12} /> {t('settings.providers.status.saved')}
            </span>
          ) : null}
        </div>
        <div className="mt-0.5 pl-[21px] font-mono text-[11px] text-ide-muted truncate">{apiKey.env_key}</div>
      </div>
      <input
        type="password"
        className="input !py-1.5 text-xs"
        placeholder={apiKey.present ? apiKey.env?.value_masked || '••••••••••••' : t('settings.providers.pasteKey', { provider: provider.display_name })}
        value={value}
        onChange={(event) => onChange(apiKey.env_key, event.target.value)}
      />
      <div className="flex items-center gap-1.5 justify-end">
        <button type="button" className="btn-secondary !px-3 !py-1.5 text-xs" disabled={busy || !value.trim()} onClick={() => onSave(provider, apiKey)}>
          {busy ? <Loader2 size={13} className="animate-spin" /> : t('common.save')}
        </button>
        {apiKey.present ? (
          <button type="button" className="btn-icon-sm hover:text-ide-error" disabled={busy} onClick={() => onDelete(apiKey)} title={t('settings.providers.deleteKey')}>
            <Trash2 size={13} />
          </button>
        ) : null}
      </div>
    </div>
  )
}

export default function ProvidersSettingsSection({ onOpenAdvancedEnv, onEnvChanged, inSignup = false }: ProvidersSettingsSectionProps) {
  const { t } = useTranslation()
  const [projection, setProjection] = useState<ProviderCredentialsResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<ProviderFilter>(inSignup ? 'all' : 'accounts')
  const [apiKeyDrafts, setApiKeyDrafts] = useState<Record<string, string>>({})
  const [busyKey, setBusyKey] = useState<string | null>(null)
  const [pendingDeviceFlow, setPendingDeviceFlow] = useState<PendingProviderOAuthDeviceFlow | null>(null)

  const loadProjection = async (options?: { clearError?: boolean }) => {
    try {
      setLoading(true)
      if (options?.clearError !== false) setError(null)
      setProjection(await apiClient.listProviderCredentials())
    } catch (err) {
      console.error('[ProvidersSettingsSection] failed to load provider credentials', err)
      setError(err instanceof Error ? err.message : t('settings.providers.errors.load'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void loadProjection()
    return subscribeProviderOAuthRefresh((event: ProviderOAuthRefreshEvent) => {
      if (event.status === 'error') {
        setError(event.message || t('settings.providers.errors.oauth'))
      } else {
        setError(null)
      }
      setBusyKey(null)
      setPendingDeviceFlow(null)
      void loadProjection({ clearError: event.status !== 'error' })
    })
  }, [])

  useEffect(() => {
    if (!pendingDeviceFlow) return
    return subscribeProviderOAuthDevicePolling({
      provider: pendingDeviceFlow.provider,
      flow: pendingDeviceFlow.flow,
      onSuccess: () => {
        setPendingDeviceFlow(null)
        setBusyKey(null)
      },
      onError: (message) => {
        setPendingDeviceFlow(null)
        setBusyKey(null)
        setError(message)
      },
    })
  }, [pendingDeviceFlow?.flow.state, pendingDeviceFlow?.provider])

  const providers = useMemo(() => {
    const keyword = query.trim().toLowerCase()
    return (projection?.providers || [])
      .filter((provider) => providerMatchesFilter(provider, filter))
      .filter((provider) => {
        if (!keyword) return true
        return [provider.provider, provider.display_name, provider.description].some((value) => String(value || '').toLowerCase().includes(keyword))
      })
  }, [filter, projection?.providers, query])

  const connectedProviders = useMemo(() => providers.filter((provider) => provider.connected), [providers])
  const otherProviders = useMemo(() => providers.filter((provider) => !provider.connected), [providers])

  const handleApiKeySave = async (provider: ProviderCredentialProjection, apiKey: ProviderCredentialApiKey) => {
    const value = (apiKeyDrafts[apiKey.env_key] || '').trim()
    if (!value) return
    const busyId = `api:${apiKey.env_key}`
    try {
      setBusyKey(busyId)
      if (apiKey.present) {
        await apiClient.updateUserEnv(apiKey.env_key, { value, category: USER_ENV_CATEGORY.LLM_PROVIDERS, label: `${provider.display_name} API Key` })
      } else {
        await apiClient.createUserEnv({ key: apiKey.env_key, value, category: USER_ENV_CATEGORY.LLM_PROVIDERS, label: `${provider.display_name} API Key`, is_secret: true })
      }
      setApiKeyDrafts((prev) => ({ ...prev, [apiKey.env_key]: '' }))
      notifyUserEnvChanged()
      await onEnvChanged?.()
      await loadProjection()
    } catch (err) {
      setError(err instanceof Error ? err.message : t('settings.providers.errors.saveKey', { key: apiKey.env_key }))
    } finally {
      setBusyKey(null)
    }
  }

  const handleApiKeyDelete = async (apiKey: ProviderCredentialApiKey) => {
    if (!window.confirm(t('settings.providers.confirmDeleteKey', { key: apiKey.env_key }))) return
    const busyId = `api:${apiKey.env_key}`
    try {
      setBusyKey(busyId)
      await apiClient.deleteUserEnv(apiKey.env_key)
      notifyUserEnvChanged()
      await onEnvChanged?.()
      await loadProjection()
    } catch (err) {
      setError(err instanceof Error ? err.message : t('settings.providers.errors.deleteKey', { key: apiKey.env_key }))
    } finally {
      setBusyKey(null)
    }
  }

  const handleOAuthStart = async (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount) => {
    const busyId = `oauth:${provider.provider}:${account.id}`
    try {
      setBusyKey(busyId)
      const start = await startProviderOAuthFlow({
        provider: provider.provider,
        profileId: null,
        authMode: account.id,
        intent: 'add',
      })
      const authUrl = String(start.authorization_url || start.verification_uri_complete || start.verification_uri || '')
      if (authUrl) window.open(authUrl, '_blank', 'noopener,noreferrer')
      if (start.flow === 'device_code' || start.user_code) {
        setPendingDeviceFlow({
          provider: provider.provider,
          accountId: account.id,
          flow: start,
          ...(authUrl ? { verificationUrl: authUrl } : {}),
        })
      } else {
        setBusyKey(null)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t('settings.providers.errors.startSignIn', { provider: provider.display_name }))
      setBusyKey(null)
    }
  }

  const handleOAuthProfileUpdate = async (
    provider: ProviderCredentialProjection,
    account: ProviderCredentialOAuthAccount,
    profile: ProviderCredentialOAuthProfile,
    patch: { display_name?: string; enabled?: boolean; priority?: number; note?: string | null }
  ) => {
    const busyId = `oauth:${provider.provider}:${account.id}:${profile.id}`
    try {
      setBusyKey(busyId)
      await apiClient.updateProviderOAuthProfile(provider.provider, profile.id, patch, account.id)
      await loadProjection()
    } catch (err) {
      setError(err instanceof Error ? err.message : t('settings.providers.errors.updateAccount', { name: profile.label }))
    } finally {
      setBusyKey(null)
    }
  }

  const handleOAuthProfileReauth = async (
    provider: ProviderCredentialProjection,
    account: ProviderCredentialOAuthAccount,
    profile: ProviderCredentialOAuthProfile
  ) => {
    const busyId = `oauth:${provider.provider}:${account.id}:${profile.id}`
    try {
      setBusyKey(busyId)
      const start = await startProviderOAuthFlow({
        provider: provider.provider,
        profileId: profile.id,
        authMode: account.id,
        intent: 'reauth',
      })
      const authUrl = String(start.authorization_url || start.verification_uri_complete || start.verification_uri || '')
      if (authUrl) window.open(authUrl, '_blank', 'noopener,noreferrer')
      if (start.flow === 'device_code' || start.user_code) {
        setPendingDeviceFlow({
          provider: provider.provider,
          accountId: account.id,
          flow: start,
          ...(authUrl ? { verificationUrl: authUrl } : {}),
        })
      } else {
        setBusyKey(null)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t('settings.providers.errors.reauthenticate', { name: profile.label }))
      setBusyKey(null)
    }
  }

  const handleOAuthProfileDisconnect = async (
    provider: ProviderCredentialProjection,
    account: ProviderCredentialOAuthAccount,
    profile: ProviderCredentialOAuthProfile
  ) => {
    if (!window.confirm(t('settings.providers.confirmDisconnectAccount', { name: profile.display_name || profile.label }))) return
    const busyId = `oauth:${provider.provider}:${account.id}:${profile.id}`
    try {
      setBusyKey(busyId)
      await apiClient.disconnectProviderOAuth(provider.provider, profile.id, account.id)
      await loadProjection()
    } catch (err) {
      setError(err instanceof Error ? err.message : t('settings.providers.errors.disconnectAccount', { name: profile.label }))
    } finally {
      setBusyKey(null)
    }
  }

  const handleOAuthDisconnect = async (provider: ProviderCredentialProjection, account: ProviderCredentialOAuthAccount) => {
    if (!window.confirm(t('settings.providers.confirmDisconnectProvider', { provider: provider.display_name, account: account.label }))) return
    const busyId = `oauth:${provider.provider}:${account.id}`
    try {
      setBusyKey(busyId)
      await apiClient.disconnectProviderOAuth(provider.provider, null, account.id)
      await loadProjection()
    } catch (err) {
      setError(err instanceof Error ? err.message : t('settings.providers.errors.disconnectProvider', { provider: provider.display_name }))
    } finally {
      setBusyKey(null)
    }
  }

  const renderProvider = (provider: ProviderCredentialProjection): ReactElement => (
    <div key={provider.provider} className="px-1 py-3">
      <div className="flex items-start gap-3">
        <ProviderBrandMark provider={provider} />
        <div className="min-w-0 flex-1 space-y-2">
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <h4 className="text-sm font-semibold text-ide-text truncate">{provider.display_name}</h4>
              <StatusPill status={provider.status} />
            </div>
            <p className="mt-0.5 text-xs text-ide-muted">{provider.description || methodSubtitle(provider, t)}</p>

            {provider.oauth_multi_account_rollout && (!provider.oauth_multi_account_rollout.automatic_selection_enabled || !provider.oauth_multi_account_rollout.safe_failover_enabled) ? (
              <p className="mt-1 text-[10px] text-ide-warning">
                {t('settings.providers.rollbackMode')} {!provider.oauth_multi_account_rollout.automatic_selection_enabled ? t('settings.providers.fixedOnly') : t('settings.providers.automaticSelection')} · {provider.oauth_multi_account_rollout.safe_failover_enabled ? t('settings.providers.safeFailoverEnabled') : t('settings.providers.safeFailoverDisabled')}
              </p>
            ) : null}
            {provider.account_insights?.external_links?.length ? (
              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[10px]">
                {provider.account_insights.external_links.map((link) => (
                  <a key={link.id} href={link.url} target="_blank" rel="noreferrer" className="text-ide-accent hover:underline">
                    {link.label}
                  </a>
                ))}
                {!provider.account_insights.usage_summary ? <span className="text-ide-muted">{t('settings.providers.usageUnavailable')}</span> : null}
              </div>
            ) : null}
          </div>

          {provider.oauth_accounts.length > 0 && filter !== 'api_keys' ? (
            <div className="-mx-1 space-y-1">
              {provider.oauth_accounts.map((account) => (
                <OAuthRow
                  key={`${provider.provider}:${account.id}`}
                  provider={provider}
                  account={account}
                  onStart={handleOAuthStart}
                  onDisconnect={handleOAuthDisconnect}
                  onProfileUpdate={handleOAuthProfileUpdate}
                  onProfileReauth={handleOAuthProfileReauth}
                  onProfileDisconnect={handleOAuthProfileDisconnect}
                  busy={Boolean(busyKey?.startsWith(`oauth:${provider.provider}:${account.id}`))}
                />
              ))}
            </div>
          ) : null}

          {provider.api_keys.length > 0 && filter !== 'accounts' ? (
            <div className="-mx-1 space-y-1">
              {provider.api_keys.map((apiKey) => (
                <ApiKeyRow
                  key={`${provider.provider}:${apiKey.env_key}`}
                  provider={provider}
                  apiKey={apiKey}
                  value={apiKeyDrafts[apiKey.env_key] || ''}
                  onChange={(key, value) => setApiKeyDrafts((prev) => ({ ...prev, [key]: value }))}
                  onSave={handleApiKeySave}
                  onDelete={handleApiKeyDelete}
                  busy={busyKey === `api:${apiKey.env_key}`}
                />
              ))}
            </div>
          ) : null}
        </div>
      </div>
    </div>
  )

  return (
    <div className="space-y-6">
      {/* Header — the reference puts search and filters on one row and has no
          page title or blurb above them (01-plugins.png starts at the search
          field). A hero heading repeated what the sidebar entry and the
          section labels already say, so the actions move up beside the
          filters and the list starts immediately. */}
      <div className="space-y-4">
        <div className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_auto] gap-3 md:items-center">
          <SettingsSearchField value={query} onChange={setQuery} placeholder={t('settings.providers.searchPlaceholder')} />
          <div className="flex items-center gap-1 shrink-0">
            <div className="flex items-center gap-0.5 rounded-lg p-0.5">
              {(['accounts', 'api_keys', 'all'] as ProviderFilter[]).map((item) => (
                <button key={item} type="button" onClick={() => setFilter(item)} className={`px-3 py-1.5 rounded-md text-xs transition-colors ${filter === item ? 'bg-ide-bg text-ide-text' : 'text-ide-muted hover:text-ide-text'}`}>
                  {item === 'api_keys' ? t('settings.providers.filters.apiKeys') : item === 'all' ? t('settings.providers.filters.all') : t('settings.providers.filters.accounts')}
                </button>
              ))}
            </div>
            <button type="button" className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs text-ide-muted transition-colors hover:text-ide-text" onClick={onOpenAdvancedEnv}>
              <TerminalSquare size={14} />
              {t('settings.providers.advancedEnv')}
            </button>
            <button type="button" className="btn-icon-sm" onClick={() => void loadProjection()} disabled={loading} title={t('common.refresh')}>
              <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
            </button>
          </div>
        </div>

        {error ? <div className="rounded-lg px-3 py-2 text-xs text-ide-error">{error}</div> : null}

        {pendingDeviceFlow ? (
          <div className="rounded-lg border px-3 py-2 text-xs text-ide-text" role="status">
            <div className="font-medium">{t('settings.providers.completeSignIn')}</div>
            {pendingDeviceFlow.flow.user_code ? (
              <div className="mt-1 text-ide-muted">
                {t('settings.providers.userCode')} <code className="font-mono text-ide-text">{pendingDeviceFlow.flow.user_code}</code>
              </div>
            ) : null}
            {pendingDeviceFlow.verificationUrl ? (
              <a href={pendingDeviceFlow.verificationUrl} target="_blank" rel="noreferrer" className="mt-1 inline-block text-ide-accent hover:underline">
                {t('settings.providers.openVerification')}
              </a>
            ) : null}
            <div className="mt-1 text-ide-muted">{t('settings.providers.autoRefresh')}</div>
          </div>
        ) : null}
      </div>

      {/* Body */}
      {loading && !projection ? (
        <div className="flex items-center justify-center py-12 text-ide-muted"><Loader2 size={20} className="animate-spin mr-2" /> {t('settings.providers.loading')}</div>
      ) : providers.length === 0 ? (
        <div className="py-12 text-center text-sm text-ide-muted">{t('settings.providers.noMatch')}</div>
      ) : (
        <div className="space-y-6">
          {connectedProviders.length > 0 ? (
            <section className="space-y-1">
              <p className="px-1 text-sm font-medium text-ide-text">{t('settings.providers.status.connected')}</p>
              <div>{connectedProviders.map(renderProvider)}</div>
            </section>
          ) : null}

          {otherProviders.length > 0 ? (
            <section className="space-y-1">
              <p className="px-1 text-sm font-medium text-ide-text">{t('settings.providers.otherProviders')}</p>
              <div>{otherProviders.map(renderProvider)}</div>
            </section>
          ) : null}
        </div>
      )}

      {/* Footer note */}
      <div className="flex items-center gap-2 px-1 text-xs">
        <Check size={14} className="text-ide-success shrink-0" />
        {t('settings.providers.advancedHint')}
      </div>
    </div>
  )
}
