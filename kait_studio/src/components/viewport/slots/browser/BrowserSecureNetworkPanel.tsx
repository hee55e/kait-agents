import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertCircle, Globe, ShieldCheck, ShieldOff } from 'lucide-react'

export interface SecureNetworkPreferences {
  version: number
  enabled: boolean
  mode: 'always' | 'site'
  endpoint: string
  siteAllowlist: string[]
  updatedAt: string
}

export interface SecureNetworkState {
  success: boolean
  profileName?: string
  preferences?: SecureNetworkPreferences
  configured?: boolean
  endpointHost?: string
  endpointPort?: number
  endpointScheme?: string
  runtimeStatus?: 'off' | 'active' | 'needs-endpoint'
  appliedMode?: string
  appliedReason?: string
  currentHostname?: string
  activeForCurrentSite?: boolean
  error?: string
}

function getBrowserApi(): KaitDesktopAPI['browser'] | null {
  const desktop = window.kaitDesktop as unknown as KaitDesktopAPI | undefined
  return desktop?.browser || null
}

/**
 * VPN-style secure network control.
 *
 * Edge Secure Network is a tunnel Microsoft operates; KAIT has no tunnel of its own.
 * What this surface controls is Chromium's proxy, which is what actually decides
 * whether traffic leaves through a tunnel. Verified on Electron 44.4.3: a webview
 * guest routed through a local proxy returned that proxy's body, and a PAC script
 * split example.com (proxied) from other.com (direct).
 *
 * The endpoint therefore belongs to the owner's tunnel — a local VPN client such as
 * WARP, a corporate proxy, or a commercial VPN's local agent. With no endpoint the
 * surface reports `needs-endpoint` and the session stays DIRECT, so it can never show
 * a protected state that is not actually protecting anything.
 */
export function useSecureNetwork(profileName: string, incognito: boolean) {
  const [state, setState] = useState<SecureNetworkState | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const requestSeqRef = useRef(0)

  const load = useCallback(
    async (currentUrl?: string) => {
      if (incognito) {
        setState(null)
        return
      }
      const api = getBrowserApi()
      if (!api?.secureNetwork?.getState) {
        setState({ success: false, error: 'api-unavailable' })
        return
      }
      const requestId = requestSeqRef.current + 1
      requestSeqRef.current = requestId
      try {
        const result = await api.secureNetwork.getState(profileName, currentUrl || '')
        if (requestSeqRef.current !== requestId) return
        setState(result)
      } catch (error) {
        if (requestSeqRef.current !== requestId) return
        setState({ success: false, error: (error as Error)?.message || 'failed' })
      }
    },
    [incognito, profileName]
  )

  const run = useCallback(
    async (
      operation: 'setEnabled' | 'setMode' | 'setEndpoint' | 'setSitePreference',
      args: unknown[]
    ) => {
      const api = getBrowserApi()
      if (!api?.secureNetwork?.[operation]) return
      setBusy(true)
      setNotice(null)
      try {
        const result = await (api.secureNetwork[operation] as (...a: unknown[]) => Promise<any>)(
          profileName,
          ...args
        )
        if (result?.success === false) {
          setNotice(result?.message || result?.error || 'Request failed.')
        }
        await load()
      } catch (error) {
        setNotice((error as Error)?.message || 'Request failed.')
      } finally {
        setBusy(false)
      }
    },
    [load, profileName]
  )

  return { state, busy, notice, load, run, setNotice }
}

interface BrowserSecureNetworkPanelProps {
  profileName: string
  incognito: boolean
  currentUrl: string
  onClose: () => void
}

export default function BrowserSecureNetworkPanel({
  profileName,
  incognito,
  currentUrl,
  onClose,
}: BrowserSecureNetworkPanelProps) {
  const { state, busy, notice, load, run, setNotice } = useSecureNetwork(profileName, incognito)
  const [endpointDraft, setEndpointDraft] = useState('')

  useEffect(() => {
    void load(currentUrl)
  }, [currentUrl, load])

  useEffect(() => {
    if (state?.preferences?.endpoint !== undefined) {
      setEndpointDraft(state.preferences.endpoint)
    }
  }, [state?.preferences?.endpoint])

  const preferences = state?.preferences
  const enabled = preferences?.enabled === true
  const configured = state?.configured === true
  const mode = preferences?.mode === 'site' ? 'site' : 'always'
  const hostname = state?.currentHostname || ''
  const allowlist = preferences?.siteAllowlist || []
  const siteAllowed = Boolean(hostname) && allowlist.includes(hostname)
  const active = state?.runtimeStatus === 'active'
  const needsEndpoint = state?.runtimeStatus === 'needs-endpoint'

  const statusLabel = !enabled
    ? 'Off'
    : needsEndpoint
      ? 'Needs endpoint'
      : mode === 'site'
        ? 'On for selected sites'
        : 'On for all sites'

  return (
    <div
      className="browser-popover absolute right-0 top-full z-20 mt-2 w-[320px] overflow-hidden rounded-2xl border p-1"
      data-testid="browser-secure-network-panel"
    >
      <div
        className="rounded-xl px-3 py-3"
        style={{ backgroundColor: 'color-mix(in srgb, var(--viewport-muted-surface) 56%, transparent)' }}
      >
        <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
          <span
            className={`browser-popover__icon flex h-7 w-7 items-center justify-center rounded-full border ${
              active ? 'browser-popover__icon--success' : ''
            }`}
          >
            {active ? <ShieldCheck size={14} /> : <ShieldOff size={14} />}
          </span>
          <span>Secure Network</span>
          <span
            className={`browser-status-badge rounded-full border px-2 py-0.5 text-[10px] ${
              active ? 'browser-status-badge--success' : ''
            }`}
          >
            {statusLabel}
          </span>
        </div>
        <div className="mt-1 text-[11px] leading-4 text-ide-muted">
          {needsEndpoint
            ? 'Set a proxy endpoint to turn this on. Until then traffic goes direct.'
            : active
              ? 'Traffic is routed through your configured tunnel.'
              : 'Traffic goes direct. Turn on to route through your tunnel.'}
        </div>
      </div>

      <div className="p-2">
        <button
          type="button"
          disabled={busy || incognito}
          onClick={() => void run('setEnabled', [!enabled])}
          className="browser-chrome-primary-button w-full rounded-full border px-3 py-1.5 text-sm transition-[filter,transform,background-color,border-color,color] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:brightness-105 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-50"
          data-testid="browser-secure-network-toggle"
        >
          {enabled ? 'Turn off' : 'Turn on'}
        </button>
      </div>

      <div className="space-y-2 px-3 pb-3">
        <div className="text-[11px] font-medium uppercase tracking-wide text-ide-muted">Endpoint</div>
        <div className="flex items-center gap-1.5">
          <input
            value={endpointDraft}
            onChange={(event) => setEndpointDraft(event.target.value)}
            placeholder="127.0.0.1:40000"
            spellCheck={false}
            className="browser-settings__search min-w-0 flex-1 rounded-lg border px-2 py-1 text-xs text-ide-text"
            data-testid="browser-secure-network-endpoint"
          />
          <button
            type="button"
            disabled={busy}
            onClick={() => void run('setEndpoint', [endpointDraft.trim()])}
            className="rounded-lg border px-2 py-1 text-xs text-ide-text transition-colors hover:bg-ide-hover/75 disabled:opacity-50"
            data-testid="browser-secure-network-endpoint-save"
          >
            Save
          </button>
        </div>
        <div className="text-[10px] leading-3.5 text-ide-muted">
          {configured
            ? `Using ${state?.endpointScheme || 'http'}://${state?.endpointHost}:${state?.endpointPort}`
            : 'No endpoint yet. Point this at your VPN client or proxy (for example WARP on 127.0.0.1:40000).'}
        </div>
      </div>

      <div className="browser-popover__divider mx-2 my-1" />

      <div className="space-y-1 px-3 py-2">
        <div className="text-[11px] font-medium uppercase tracking-wide text-ide-muted">Scope</div>
        <label className="flex cursor-pointer items-start gap-2 rounded-lg px-1 py-1 text-xs text-ide-text">
          <input
            type="radio"
            name="secure-network-mode"
            checked={mode === 'always'}
            disabled={busy}
            onChange={() => void run('setMode', ['always'])}
            className="mt-0.5"
            data-testid="browser-secure-network-mode-always"
          />
          <span>
            <span className="block">Always on</span>
            <span className="block text-[10px] text-ide-muted">Every site goes through the tunnel.</span>
          </span>
        </label>
        <label className="flex cursor-pointer items-start gap-2 rounded-lg px-1 py-1 text-xs text-ide-text">
          <input
            type="radio"
            name="secure-network-mode"
            checked={mode === 'site'}
            disabled={busy}
            onChange={() => void run('setMode', ['site'])}
            className="mt-0.5"
            data-testid="browser-secure-network-mode-site"
          />
          <span>
            <span className="block">Only on selected sites</span>
            <span className="block text-[10px] text-ide-muted">Everything else goes direct.</span>
          </span>
        </label>
      </div>

      {mode === 'site' && (
        <>
          <div className="browser-popover__divider mx-2 my-1" />
          <div className="space-y-1 px-3 py-2">
            <div className="flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wide text-ide-muted">
              <Globe size={11} />
              <span>This site</span>
            </div>
            {hostname ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => void run('setSitePreference', [hostname, !siteAllowed])}
                className="flex w-full items-center justify-between rounded-lg border px-2 py-1.5 text-xs text-ide-text transition-colors hover:bg-ide-hover/75 disabled:opacity-50"
                data-testid="browser-secure-network-site-toggle"
              >
                <span className="truncate">{hostname}</span>
                <span className={siteAllowed ? 'text-ide-text' : 'text-ide-muted'}>
                  {siteAllowed ? 'Allowed' : 'Direct'}
                </span>
              </button>
            ) : (
              <div className="text-[10px] text-ide-muted">Open a site to add it.</div>
            )}
            {allowlist.length > 0 && (
              <div className="pt-1">
                <div className="text-[10px] uppercase tracking-wide text-ide-muted">
                  Allowed sites ({allowlist.length})
                </div>
                <ul className="mt-1 max-h-24 space-y-0.5 overflow-y-auto">
                  {allowlist.map((entry) => (
                    <li key={entry} className="flex items-center justify-between gap-2 text-[11px] text-ide-text">
                      <span className="truncate">{entry}</span>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void run('setSitePreference', [entry, false])}
                        className="text-ide-muted transition-colors hover:text-ide-text disabled:opacity-50"
                        aria-label={`Remove ${entry}`}
                      >
                        Remove
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </>
      )}

      {(notice || state?.error) && (
        <div className="mx-2 mb-2 flex items-start gap-1.5 rounded-lg border px-2 py-1.5 text-[10px] text-ide-muted">
          <AlertCircle size={11} className="mt-0.5 shrink-0" />
          <span>{notice || state?.error}</span>
        </div>
      )}

      <div className="px-3 pb-2">
        <button
          type="button"
          onClick={onClose}
          className="w-full rounded-lg border px-2 py-1 text-[11px] text-ide-muted transition-colors hover:bg-ide-hover/75"
        >
          Close
        </button>
      </div>
    </div>
  )
}
