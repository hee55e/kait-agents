/**
 * BrowserConnectorPanel — native-browser connector → Settings tab (manifest settings_panel: 'browser').
 *
 * Ownership on this screen:
 * - NativePolicyConfigPanel keeps owning BROWSER_CONFIG's master switch, the per-action rules and
 *   the boolean fields. This panel never redraws them.
 * - This panel owns BROWSER_CONFIG.allowed_runtimes (three rows with on/off), the owner's pick of
 *   the isolated binary (user env KAIT_BROWSER_ISOLATED_EXECUTABLE) and read-only download facts.
 * - Status badges come from GET /viewport/browser/runtimes, a read-only probe that can answer
 *   "확인 안 됨". "Installed" never means "connected": the user_chrome badge comes only from the
 *   row's schema 2 `connection` block (the connector hub's answer).
 * - The owner's browser (standard model): [연결] pairs a browser profile ONCE (code + one [허용] in
 *   the browser, no tab list, no test session afterwards); the row switch (allowed_runtimes) turns
 *   AI use on and off without touching the pairing; [연결 해제] removes it on both sides;
 *   [다시 연결] reopens the no-approval reconnect page when the helper is missing. Those calls live
 *   in shared/browserConnectorTrustApi.ts; this panel never opens a viewport session.
 * - The switches show this account's saved value. When the probe's policy_allowed (what the tool
 *   gate applies, which can come from the KAIT process env when the account saved nothing) says
 *   otherwise, a note names the rows instead of letting a switch claim a state the gate ignores.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle,
  AppWindow,
  Box,
  Copy,
  Download,
  FolderOpen,
  Info,
  Link2,
  Loader2,
  Puzzle,
  RefreshCw,
  RotateCcw,
  Star,
  Unplug,
  UserRound,
} from 'lucide-react'

import { useTranslation } from '../../locales'
import { subscribeUserEnvChanged } from '../../stores/envStore'
import { copyTextToClipboard } from '../../utils/clipboard'
import NativePolicyConfigPanel from './NativePolicyConfigPanel'
import { getConnectorApiErrorMessage } from './shared/apiError'
import {
  fetchBrowserRuntimeAvailability,
  loadAllowedBrowserRuntimes,
  saveAllowedBrowserRuntimes,
  saveIsolatedExecutable,
} from './shared/browserConnectorPanelStore'
import {
  makeDefaultBrowserTrust,
  readConnectorApiFailure,
  resumeBrowserTrust,
  revokeBrowserTrust,
  startBrowserPairing,
  waitForBrowserPairing,
  type BrowserPairingStart,
} from './shared/browserConnectorTrustApi'
import {
  BROWSER_PANEL_OWNED_POLICY_FIELDS,
  BROWSER_RUNTIME_IDS,
  USER_BROWSER_EXTENSIONS_PAGE,
  activeTrusts,
  autoReconnectKey,
  canMakeDefaultTrust,
  canResumeTrust,
  connectErrorKey,
  connectedWithoutReconnectHelper,
  connectionNoteKey,
  edgeExecutable,
  familyHasActiveTrust,
  findRuntimeRow,
  formatConnectorTime,
  installedProfiles,
  isolatedExecutableChoice,
  isolatedRuntimeBadge,
  pairingEndMessage,
  runtimePolicyMismatches,
  trustBadge,
  trustBrowserName,
  trustHint,
  trustsUnknown,
  turningOffBlocksEverything,
  userBrowserBadge,
  userChromeRuntimeBadge,
  visibleRuntimeBadge,
  withRuntime,
  type BrowserBadge,
  type BrowserBadgeTone,
  type BrowserConnectorTrustInfo,
  type BrowserRuntimeAvailabilityResponse,
  type BrowserRuntimeId,
  type IsolatedExecutableChoice,
  type UserBrowserAvailability,
  type UserBrowserFamily,
  type UserChromeConnectionInfo,
} from './shared/browserRuntimeRows'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { NATIVE_POLICY_CONFIG_SPECS, translateNativePolicyActionLabel } from './shared/nativePolicyConfigContract'
import { useConnectorFeedback } from './shared/useConnectorFeedback'

interface BrowserConnectorPanelProps {
  embedded?: boolean
  connector?: {
    id?: string
    metadata?: Record<string, unknown> | null
  } | null
}

type AvailabilityState = 'loading' | 'ready' | 'error'

/** One [연결] in progress: the code the owner compares, never the ticket (Studio never sees it). */
interface PairingProgress {
  family: UserBrowserFamily
  phase: 'starting' | 'waiting' | 'claimed'
  code: string | null
  browserName: string
}

interface ConnectorResult {
  tone: 'ok' | 'warn' | 'error'
  text: string
}

// After [다시 연결] the page reconnects in a few seconds; re-read the state a few times.
const RESUME_FOLLOW_UP_MS = [2_000, 5_000, 10_000]

const RESULT_TONE_CLASS: Record<ConnectorResult['tone'], string> = {
  ok: 'text-ide-success',
  warn: 'text-ide-warning',
  error: 'text-ide-error',
}

const BADGE_TONE_CLASS: Record<BrowserBadgeTone, string> = {
  ok: 'border-ide-success/40 text-ide-success',
  warn: 'border-ide-warning/50 text-ide-warning',
  muted: 'border-ide-border text-ide-muted',
  unknown: 'border-dashed border-ide-border text-ide-muted',
}

const ACTION_BUTTON_CLASS =
  'settings-action-btn inline-flex min-h-[44px] items-center gap-1.5 px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-50 md:min-h-[32px]'

const BROWSER_POLICY_SPEC = NATIVE_POLICY_CONFIG_SPECS.browser

function hasDesktopBrowser(): boolean {
  return typeof window !== 'undefined' && Boolean(window.kaitDesktop?.browser)
}

function desktopRevealPath(): ((path: string) => Promise<{ success: boolean; reason?: string }>) | null {
  if (typeof window === 'undefined') return null
  const revealPath = window.kaitDesktop?.shellPath?.revealPath
  return typeof revealPath === 'function' ? revealPath : null
}

function StatusBadge({ badge, testId }: { badge: BrowserBadge; testId: string }) {
  const { t } = useTranslation()
  return (
    <span
      data-testid={testId}
      data-tone={badge.tone}
      className={clsx(
        'inline-flex max-w-full items-center rounded-full border px-2 py-0.5 text-[11px] leading-4',
        BADGE_TONE_CLASS[badge.tone],
      )}
    >
      {t(badge.labelKey, badge.params)}
    </span>
  )
}

function BrowserConnectorPanel({ embedded = true, connector }: BrowserConnectorPanelProps) {
  const { t, locale } = useTranslation()
  const { error, success, notice, clearAll, showError, showSuccess, showNotice } = useConnectorFeedback()

  const [runtimes, setRuntimes] = useState<BrowserRuntimeId[] | null>(null)
  const [runtimesLoadFailed, setRuntimesLoadFailed] = useState(false)
  const [savingRuntimes, setSavingRuntimes] = useState(false)
  const [pendingBlockAll, setPendingBlockAll] = useState<BrowserRuntimeId | null>(null)

  const [availability, setAvailability] = useState<BrowserRuntimeAvailabilityResponse | null>(null)
  const [availabilityState, setAvailabilityState] = useState<AvailabilityState>('loading')
  // Which availability request the shown probe came from, and the last one issued before a save:
  // policy_allowed is compared with the switches only when the probe was read after that save.
  const [shownAvailabilityRequest, setShownAvailabilityRequest] = useState(0)
  const availabilityBeforeSave = useRef(0)

  const [isolatedChoice, setIsolatedChoice] = useState<IsolatedExecutableChoice>('auto')
  const [isolatedPathText, setIsolatedPathText] = useState('')
  const [savingIsolated, setSavingIsolated] = useState(false)

  const [installOpenFor, setInstallOpenFor] = useState<UserBrowserFamily | null>(null)
  const [pairing, setPairing] = useState<PairingProgress | null>(null)
  const [connectorResult, setConnectorResult] = useState<ConnectorResult | null>(null)
  const [pendingRevoke, setPendingRevoke] = useState<string | null>(null)
  const [trustBusy, setTrustBusy] = useState<string | null>(null)

  const desktopBrowser = hasDesktopBrowser()
  const revealPath = desktopRevealPath()
  // Latest request wins: an older read that resolves late must not overwrite a newer one.
  const availabilityRequest = useRef(0)
  const runtimesRequest = useRef(0)
  // A newer [연결] (or leaving the panel) abandons the older wait; the hub keeps its own state.
  const pairingRun = useRef(0)
  const followUpTimers = useRef<number[]>([])
  // The switch value when a pairing finishes (the wait outlives the render that started it).
  const runtimesNow = useRef<BrowserRuntimeId[] | null>(null)

  useEffect(() => {
    runtimesNow.current = runtimes
  }, [runtimes])

  useEffect(() => {
    const timers = followUpTimers.current
    return () => {
      pairingRun.current += 1
      timers.forEach((timer) => window.clearTimeout(timer))
      timers.length = 0
    }
  }, [])

  const refreshAvailability = useCallback(async () => {
    const request = ++availabilityRequest.current
    setAvailabilityState((current) => (current === 'ready' ? current : 'loading'))
    try {
      const next = await fetchBrowserRuntimeAvailability()
      if (request !== availabilityRequest.current) return
      setAvailability(next)
      setShownAvailabilityRequest(request)
      setAvailabilityState('ready')
    } catch (err) {
      if (request !== availabilityRequest.current) return
      console.error('Failed to load browser runtime availability:', err)
      setAvailability(null)
      setAvailabilityState('error')
    }
  }, [])

  const loadRuntimes = useCallback(async () => {
    const request = ++runtimesRequest.current
    try {
      const next = await loadAllowedBrowserRuntimes()
      if (request !== runtimesRequest.current) return
      setRuntimesLoadFailed(false)
      setRuntimes(next)
    } catch (err) {
      if (request !== runtimesRequest.current) return
      console.error('Failed to load BROWSER_CONFIG.allowed_runtimes:', err)
      setRuntimesLoadFailed(true)
    }
  }, [])

  useEffect(() => {
    void loadRuntimes()
    void refreshAvailability()
  }, [loadRuntimes, refreshAvailability])

  useEffect(() => subscribeUserEnvChanged(() => {
    // The policy panel on this screen (or another window) saved: re-read what the rows show.
    void loadRuntimes()
    void refreshAvailability()
  }), [loadRuntimes, refreshAvailability])

  const setting = availability?.isolated_executable_setting ?? null
  const edge = useMemo(() => edgeExecutable(availability), [availability])
  const savedIsolatedChoice = isolatedExecutableChoice(setting?.owner_value, edge)

  useEffect(() => {
    // Follow what the backend resolved after every load or save.
    setIsolatedChoice(savedIsolatedChoice)
    setIsolatedPathText(savedIsolatedChoice === 'path' ? setting?.owner_value || '' : '')
  }, [savedIsolatedChoice, setting?.owner_value])

  const applyRuntimes = async (next: BrowserRuntimeId[]) => {
    setPendingBlockAll(null)
    setSavingRuntimes(true)
    clearAll()
    try {
      const saved = await saveAllowedBrowserRuntimes(next)
      runtimesRequest.current += 1
      availabilityBeforeSave.current = availabilityRequest.current
      setRuntimes(saved)
      showSuccess(t('connectorDetails.browserPanel.feedback.saved'), 3000)
    } catch (err) {
      console.error('Failed to save BROWSER_CONFIG.allowed_runtimes:', err)
      showError(getConnectorApiErrorMessage(err, t('connectorDetails.browserPanel.feedback.saveFailed')))
    } finally {
      setSavingRuntimes(false)
      void refreshAvailability()
    }
  }

  const toggleRuntime = (runtime: BrowserRuntimeId, enabled: boolean) => {
    if (!runtimes || savingRuntimes) return
    if (!enabled && turningOffBlocksEverything(runtimes, runtime)) {
      // S3: an empty list blocks the browser tool entirely. Say so before saving it.
      setPendingBlockAll(runtime)
      return
    }
    void applyRuntimes(withRuntime(runtimes, runtime, enabled))
  }

  const applyIsolatedExecutable = async (value: string | null) => {
    if (!setting) return
    setSavingIsolated(true)
    clearAll()
    try {
      await saveIsolatedExecutable(setting.env_key, value, Boolean(setting.owner_value))
      showSuccess(t('connectorDetails.browserPanel.isolatedBrowser.saved'), 3000)
    } catch (err) {
      console.error('Failed to save the isolated browser executable:', err)
      setIsolatedChoice(savedIsolatedChoice)
      showError(getConnectorApiErrorMessage(err, t('connectorDetails.browserPanel.isolatedBrowser.saveFailed')))
    } finally {
      setSavingIsolated(false)
      await refreshAvailability()
    }
  }

  const selectIsolatedChoice = (choice: IsolatedExecutableChoice) => {
    setIsolatedChoice(choice)
    if (choice === 'auto') void applyIsolatedExecutable(null)
    else if (choice === 'edge' && edge) void applyIsolatedExecutable(edge)
    else if (choice === 'path') setIsolatedPathText(setting?.owner_value && savedIsolatedChoice === 'path' ? setting.owner_value : '')
  }

  const copyText = async (text: string) => {
    try {
      await copyTextToClipboard(text)
      showNotice(t('connectorDetails.browserPanel.install.copied'), 2000)
    } catch {
      showError(t('connectorDetails.browserPanel.install.copyFailed'), 4000)
    }
  }

  const openDownloadsFolder = async (directory: string) => {
    if (!revealPath) return
    try {
      const result = await revealPath(directory)
      if (!result.success) showError(t('connectorDetails.browserPanel.downloads.openFailed'), 4000)
    } catch {
      showError(t('connectorDetails.browserPanel.downloads.openFailed'), 4000)
    }
  }

  const failureText = (err: unknown, browser: string) => {
    const failure = readConnectorApiFailure(err)
    return t(connectErrorKey(failure.errorCode, failure.reason), { browser, message: failure.message || '' })
  }

  /** [연결]: pair this browser once. "연결됨" only when the hub says the extension proved the key. */
  const pairBrowser = async (browser: UserBrowserAvailability) => {
    const run = ++pairingRun.current
    setConnectorResult(null)
    setPendingRevoke(null)
    setPairing({ family: browser.family, phase: 'starting', code: null, browserName: browser.display_name })
    let start: BrowserPairingStart
    try {
      start = await startBrowserPairing(browser.family)
    } catch (err) {
      if (run !== pairingRun.current) return
      console.error('Failed to start the browser pairing:', err)
      setPairing(null)
      setConnectorResult({ tone: 'error', text: failureText(err, browser.display_name) })
      void refreshAvailability()
      return
    }
    if (run !== pairingRun.current) return
    const browserName = start.browser_name || browser.display_name
    setPairing({ family: browser.family, phase: 'waiting', code: start.code, browserName })
    const result = await waitForBrowserPairing(start, {
      isCancelled: () => run !== pairingRun.current,
      onProgress: (state) => setPairing((current) => (
        current && current.family === browser.family ? { ...current, phase: state === 'claimed' ? 'claimed' : 'waiting' } : current
      )),
    })
    if (result === null || run !== pairingRun.current) return
    setPairing(null)
    // The switch's state when the pairing ended; unknown (null) when the policy could not be read.
    const allowed = runtimesNow.current === null ? null : runtimesNow.current.includes('user_chrome')
    const message = pairingEndMessage(result.end, result.errorCode, allowed)
    setConnectorResult({
      tone: message.tone,
      text: t(message.key, { browser: browserName, runtime: runtimeTitle('user_chrome') }),
    })
    if (message.suggestsInstall) setInstallOpenFor(browser.family)
    void refreshAvailability()
  }

  /** [연결 해제]: effective in KAIT at once; the answer says whether the browser heard it. */
  const revokeTrust = async (trust: BrowserConnectorTrustInfo) => {
    const browser = trustBrowserName(trust)
    setPendingRevoke(null)
    setConnectorResult(null)
    setTrustBusy(trust.trust_id)
    try {
      const result = await revokeBrowserTrust(trust.trust_id)
      const parts = [
        t(result.delivered_to_browser
          ? 'connectorDetails.browserPanel.trusts.revoked'
          : 'connectorDetails.browserPanel.trusts.revokedNotDelivered', { browser }),
      ]
      if (result.sessions_ended > 0) {
        parts.push(t('connectorDetails.browserPanel.trusts.sessionsEnded', { count: result.sessions_ended }))
      }
      setConnectorResult({ tone: result.delivered_to_browser ? 'ok' : 'warn', text: parts.join(' ') })
    } catch (err) {
      console.error('Failed to disconnect the browser pairing:', err)
      setConnectorResult({ tone: 'error', text: failureText(err, browser) })
    } finally {
      setTrustBusy(null)
      void refreshAvailability()
    }
  }

  const makeDefaultTrust = async (trust: BrowserConnectorTrustInfo) => {
    const browser = trustBrowserName(trust)
    setConnectorResult(null)
    setTrustBusy(trust.trust_id)
    try {
      await makeDefaultBrowserTrust(trust.trust_id)
      setConnectorResult({ tone: 'ok', text: t('connectorDetails.browserPanel.trusts.defaultSaved', { browser }) })
    } catch (err) {
      console.error('Failed to make the browser pairing the default:', err)
      setConnectorResult({ tone: 'error', text: failureText(err, browser) })
    } finally {
      setTrustBusy(null)
      void refreshAvailability()
    }
  }

  /** [다시 연결]: opens the no-approval reconnect page; the state row says whether it reconnected. */
  const resumeTrust = async (trust: BrowserConnectorTrustInfo) => {
    const browser = trustBrowserName(trust)
    setConnectorResult(null)
    setTrustBusy(trust.trust_id)
    try {
      const resumed = await resumeBrowserTrust(trust.trust_id)
      setConnectorResult({
        tone: 'ok',
        text: t('connectorDetails.browserPanel.trusts.resumeOpened', { browser: resumed.browser_name || browser }),
      })
      for (const delay of RESUME_FOLLOW_UP_MS) {
        followUpTimers.current.push(window.setTimeout(() => void refreshAvailability(), delay))
      }
    } catch (err) {
      console.error('Failed to open the reconnect page:', err)
      setConnectorResult({ tone: 'error', text: failureText(err, browser) })
    } finally {
      setTrustBusy(null)
      void refreshAvailability()
    }
  }

  const runtimeTitle = (runtime: BrowserRuntimeId) => {
    if (runtime === 'visible') return t('connectorDetails.browserPanel.runtimes.visible.title')
    if (runtime === 'isolated') return t('connectorDetails.browserPanel.runtimes.isolated.title')
    return t('connectorDetails.browserPanel.runtimes.userChrome.title')
  }

  const runtimeDescription = (runtime: BrowserRuntimeId) => {
    if (runtime === 'visible') return t('connectorDetails.browserPanel.runtimes.visible.description')
    if (runtime === 'isolated') return t('connectorDetails.browserPanel.runtimes.isolated.description')
    return t('connectorDetails.browserPanel.runtimes.userChrome.description')
  }

  const runtimeBadge = (runtime: BrowserRuntimeId): BrowserBadge => {
    if (runtime === 'visible') return visibleRuntimeBadge(desktopBrowser)
    if (availabilityState === 'loading' && !availability) {
      return { tone: 'unknown', labelKey: 'connectorDetails.browserPanel.status.checking' }
    }
    if (runtime === 'isolated') return isolatedRuntimeBadge(findRuntimeRow(availability, 'isolated'), availability)
    return userChromeRuntimeBadge(findRuntimeRow(availability, 'user_chrome'))
  }

  const runtimeIcon = (runtime: BrowserRuntimeId) => {
    if (runtime === 'visible') return <AppWindow size={16} />
    if (runtime === 'isolated') return <Box size={16} />
    return <UserRound size={16} />
  }

  const renderIsolatedPicker = () => {
    const row = findRuntimeRow(availability, 'isolated')
    if (!row || !setting) {
      return (
        <p className="mt-2 text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.isolatedBrowser.unavailable')}</p>
      )
    }
    const operatorValue = !setting.owner_value && row.configured_executable ? row.configured_executable : null
    const pathLooksLikeEdge = /msedge(\.exe)?$/i.test(isolatedPathText.trim())
    const showEdgeWarning = isolatedChoice === 'edge' || (isolatedChoice === 'path' && pathLooksLikeEdge)
    return (
      <div className="mt-3 w-full space-y-2" data-testid="browser-isolated-executable">
        <label className="block text-xs font-medium text-ide-text" htmlFor="browser-isolated-executable-choice">
          {t('connectorDetails.browserPanel.isolatedBrowser.label')}
        </label>
        <select
          id="browser-isolated-executable-choice"
          value={isolatedChoice}
          disabled={!setting.owner_editable || savingIsolated}
          onChange={(event: ChangeEvent<HTMLSelectElement>) => selectIsolatedChoice(event.target.value as IsolatedExecutableChoice)}
          className="settings-select w-full md:w-auto"
        >
          <option value="auto">{t('connectorDetails.browserPanel.isolatedBrowser.auto')}</option>
          <option value="edge" disabled={!edge}>{t('connectorDetails.browserPanel.isolatedBrowser.edge')}</option>
          <option value="path">{t('connectorDetails.browserPanel.isolatedBrowser.path')}</option>
        </select>
        {!setting.owner_editable && (
          <p className="text-[11px] text-ide-muted">
            {t('connectorDetails.browserPanel.isolatedBrowser.readOnlyServer', { envKey: setting.env_key })}
          </p>
        )}
        {setting.owner_editable && !edge && (
          <p className="text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.isolatedBrowser.edgeMissing')}</p>
        )}
        {isolatedChoice === 'auto' && (
          <p className="text-[11px] text-ide-muted">
            {operatorValue
              ? t('connectorDetails.browserPanel.isolatedBrowser.autoOperatorHint', { envKey: setting.env_key, path: operatorValue })
              : t('connectorDetails.browserPanel.isolatedBrowser.autoHint')}
          </p>
        )}
        {isolatedChoice === 'path' && setting.owner_editable && (
          <div className="flex w-full flex-col gap-2 md:flex-row">
            <input
              type="text"
              value={isolatedPathText}
              aria-label={t('connectorDetails.browserPanel.isolatedBrowser.pathLabel')}
              placeholder={t('connectorDetails.browserPanel.isolatedBrowser.pathPlaceholder')}
              onChange={(event: ChangeEvent<HTMLInputElement>) => setIsolatedPathText(event.target.value)}
              className="settings-input w-full font-mono text-xs"
              spellCheck={false}
            />
            <button
              type="button"
              className={ACTION_BUTTON_CLASS}
              disabled={savingIsolated || !isolatedPathText.trim()}
              onClick={() => void applyIsolatedExecutable(isolatedPathText)}
            >
              {savingIsolated ? <Loader2 size={12} className="animate-spin" /> : null}
              {t('connectorDetails.browserPanel.isolatedBrowser.apply')}
            </button>
          </div>
        )}
        {showEdgeWarning && (
          <p role="note" data-testid="browser-isolated-edge-warning" className="flex items-start gap-1.5 text-[11px] text-ide-warning">
            <AlertTriangle size={12} className="mt-0.5 shrink-0" />
            <span>{t('connectorDetails.browserPanel.isolatedBrowser.edgeWarning')}</span>
          </p>
        )}
        {row.configured_executable_valid === false && row.configured_executable && (
          <p role="note" className="flex items-start gap-1.5 text-[11px] text-ide-warning">
            <AlertTriangle size={12} className="mt-0.5 shrink-0" />
            <span>{t('connectorDetails.browserPanel.isolatedBrowser.configuredMissing', { path: row.configured_executable })}</span>
          </p>
        )}
        {row.executable && (
          <p className="break-all font-mono text-[11px] text-ide-muted">
            {t('connectorDetails.browserPanel.isolatedBrowser.current', { path: row.executable })}
          </p>
        )}
        <p className="text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.isolatedBrowser.appliesNext')}</p>
      </div>
    )
  }

  const renderInstallCard = (browser: UserBrowserAvailability) => {
    const extension = findRuntimeRow(availability, 'user_chrome')?.extension ?? null
    const page = USER_BROWSER_EXTENSIONS_PAGE[browser.family]
    return (
      <div
        className="mt-2 w-full space-y-2 rounded-lg border border-ide-border p-3"
        data-testid={`browser-install-card-${browser.family}`}
      >
        <div className="flex items-center gap-1.5 text-xs font-semibold text-ide-text">
          <Puzzle size={14} />
          {t('connectorDetails.browserPanel.install.title', { browser: browser.display_name })}
        </div>
        <p role="note" className="text-[11px] text-ide-warning">{t('connectorDetails.browserPanel.install.storeNotice')}</p>
        <dl className="space-y-1 text-[11px]">
          <div>
            <dt className="text-ide-muted">{t('connectorDetails.browserPanel.install.extensionName')}</dt>
            <dd className="text-ide-text">KAIT Browser Connector</dd>
          </div>
          {extension && (
            <div>
              <dt className="text-ide-muted">{t('connectorDetails.browserPanel.install.extensionId')}</dt>
              <dd className="break-all font-mono text-ide-text" data-testid="browser-install-extension-id">{extension.connect_id}</dd>
              <dd className="text-ide-muted">{t('connectorDetails.browserPanel.install.extensionIdHint')}</dd>
            </div>
          )}
          <div>
            <dt className="text-ide-muted">{t('connectorDetails.browserPanel.install.folder')}</dt>
            {extension?.directory ? (
              <dd className="flex flex-wrap items-center gap-2">
                <span className="break-all font-mono text-ide-text" data-testid="browser-install-folder">{extension.directory}</span>
                <button type="button" className={ACTION_BUTTON_CLASS} onClick={() => void copyText(extension.directory || '')}>
                  <Copy size={12} />
                  {t('connectorDetails.browserPanel.install.copy')}
                </button>
              </dd>
            ) : (
              <dd role="note" className="text-ide-warning">
                {t('connectorDetails.browserPanel.install.folderMissing', { envKey: 'KAIT_BROWSER_EXTENSION_DIR' })}
              </dd>
            )}
          </div>
        </dl>
        <ol className="list-decimal space-y-1 pl-4 text-[11px] text-ide-text" data-testid={`browser-install-steps-${browser.family}`}>
          <li>
            {t('connectorDetails.browserPanel.install.step1', { browser: browser.display_name, page })}{' '}
            <button type="button" className="underline decoration-dotted" onClick={() => void copyText(page)}>
              {t('connectorDetails.browserPanel.install.copyPage', { page })}
            </button>
          </li>
          <li>{t('connectorDetails.browserPanel.install.step2')}</li>
          <li>{t('connectorDetails.browserPanel.install.step3', { browser: browser.display_name })}</li>
        </ol>
        <p className="text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.install.pageHint', { page })}</p>
      </div>
    )
  }

  const renderPairingProgress = (progress: PairingProgress) => (
    <div
      role="status"
      aria-live="polite"
      className="mt-2 w-full space-y-1 rounded-lg border border-ide-border p-3"
      data-testid={`browser-pairing-${progress.family}`}
      data-phase={progress.phase}
    >
      {progress.phase === 'starting' ? (
        <p className="flex items-center gap-1.5 text-[11px] text-ide-muted">
          <Loader2 size={12} className="animate-spin" />
          {t('connectorDetails.browserPanel.pairing.starting', { browser: progress.browserName })}
        </p>
      ) : (
        <>
          <p className="text-[11px] text-ide-text">
            {t('connectorDetails.browserPanel.pairing.compare', { browser: progress.browserName })}
          </p>
          <div className="text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.pairing.codeLabel')}</div>
          <div data-testid="browser-pairing-code" className="break-all font-mono text-lg font-semibold tracking-widest text-ide-text">
            {progress.code}
          </div>
          <p className="flex items-center gap-1.5 text-[11px] text-ide-muted">
            <Loader2 size={12} className="animate-spin" />
            {progress.phase === 'claimed'
              ? t('connectorDetails.browserPanel.pairing.finishing')
              : t('connectorDetails.browserPanel.pairing.waiting')}
          </p>
        </>
      )}
    </div>
  )

  const renderTrust = (trust: BrowserConnectorTrustInfo, connection: UserChromeConnectionInfo | null) => {
    const name = trustBrowserName(trust)
    const hint = trustHint(trust)
    const busy = trustBusy === trust.trust_id
    const actionsDisabled = trustBusy !== null || pairing !== null
    const several = activeTrusts(connection).length > 1
    const noTime = t('connectorDetails.browserPanel.trusts.noTime')
    return (
      <div key={trust.trust_id} className="rounded-lg border border-ide-border p-3" data-testid={`browser-trust-${trust.trust_id}`}>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium text-ide-text">{name}</span>
          <StatusBadge badge={trustBadge(trust)} testId={`browser-trust-status-${trust.trust_id}`} />
          {trust.status === 'active' && trust.default && several && (
            <span
              className="inline-flex items-center rounded-full border border-ide-border px-2 py-0.5 text-[11px] leading-4 text-ide-text"
              data-testid={`browser-trust-default-${trust.trust_id}`}
            >
              {t('connectorDetails.browserPanel.trusts.defaultChip')}
            </span>
          )}
        </div>
        <div className="mt-1 space-y-0.5 text-[11px] text-ide-muted">
          {trust.profile_directory && (
            <p className="break-all">{t('connectorDetails.browserPanel.trusts.profile', { profile: trust.profile_directory })}</p>
          )}
          <p>{t('connectorDetails.browserPanel.trusts.pairedAt', { time: formatConnectorTime(trust.created_at, locale) ?? noTime })}</p>
          <p>{t('connectorDetails.browserPanel.trusts.lastAuthAt', { time: formatConnectorTime(trust.last_auth_at, locale) ?? noTime })}</p>
          {trust.status === 'active' && (
            <p data-testid={`browser-trust-auto-${trust.trust_id}`}>{t(autoReconnectKey(trust))}</p>
          )}
          {trust.sessions > 0 && (
            <p>{t('connectorDetails.browserPanel.trusts.sessions', { count: trust.sessions })}</p>
          )}
        </div>
        {hint && (
          <p role="note" className="mt-1 text-[11px] text-ide-text" data-testid={`browser-trust-hint-${trust.trust_id}`}>
            {t(hint.key, hint.params)}
          </p>
        )}
        {trust.status === 'active' && (
          <div className="mt-2 flex flex-wrap gap-2">
            {canResumeTrust(trust) && (
              <button type="button" className={ACTION_BUTTON_CLASS} disabled={actionsDisabled} onClick={() => void resumeTrust(trust)}>
                {busy ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                {t('connectorDetails.browserPanel.trusts.resume')}
              </button>
            )}
            {canMakeDefaultTrust(trust, connection) && (
              <button type="button" className={ACTION_BUTTON_CLASS} disabled={actionsDisabled} onClick={() => void makeDefaultTrust(trust)}>
                <Star size={12} />
                {t('connectorDetails.browserPanel.trusts.makeDefault')}
              </button>
            )}
            <button
              type="button"
              className={ACTION_BUTTON_CLASS}
              disabled={actionsDisabled}
              aria-expanded={pendingRevoke === trust.trust_id}
              onClick={() => setPendingRevoke(trust.trust_id)}
            >
              <Unplug size={12} />
              {t('connectorDetails.browserPanel.trusts.disconnect')}
            </button>
          </div>
        )}
        {pendingRevoke === trust.trust_id && (
          <div
            role="group"
            aria-labelledby={`browser-trust-revoke-title-${trust.trust_id}`}
            className="mt-2 w-full space-y-2 rounded-lg border border-ide-border p-3"
            data-testid={`browser-trust-revoke-confirm-${trust.trust_id}`}
          >
            <div id={`browser-trust-revoke-title-${trust.trust_id}`} className="text-xs font-semibold text-ide-text">
              {t('connectorDetails.browserPanel.trusts.disconnectConfirmTitle', { browser: name })}
            </div>
            <p className="text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.trusts.disconnectConfirmBody')}</p>
            <div className="flex flex-wrap gap-2">
              <button type="button" className={clsx(ACTION_BUTTON_CLASS, 'text-ide-error')} onClick={() => void revokeTrust(trust)}>
                {t('connectorDetails.browserPanel.trusts.disconnectConfirm')}
              </button>
              <button type="button" className={ACTION_BUTTON_CLASS} onClick={() => setPendingRevoke(null)}>
                {t('connectorDetails.browserPanel.trusts.cancel')}
              </button>
            </div>
          </div>
        )}
      </div>
    )
  }

  const renderUnpairedBrowser = (browser: UserBrowserAvailability, connectBlocked: boolean) => {
    const profiles = installedProfiles(browser)
    const pairingHere = pairing?.family === browser.family ? pairing : null
    const connectDisabled = pairing !== null || trustBusy !== null || connectBlocked
      || !browser.connect_supported || !browser.browser_installed
    return (
      <div
        key={browser.family}
        className="rounded-lg border border-ide-border p-3"
        data-testid={`browser-owner-browser-${browser.family}`}
      >
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium text-ide-text">{browser.display_name}</span>
          <StatusBadge badge={userBrowserBadge(browser)} testId={`browser-owner-browser-status-${browser.family}`} />
        </div>
        {profiles.length > 0 && (
          <p className="mt-1 break-all text-[11px] text-ide-muted">
            {t('connectorDetails.browserPanel.userBrowsers.profilesInstalled', { profiles: profiles.join(', ') })}
          </p>
        )}
        {browser.profiles_truncated && (
          <p className="mt-1 text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.userBrowsers.profilesTruncated')}</p>
        )}
        {!browser.connect_supported && browser.browser_installed && (
          <p className="mt-1 text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.userBrowsers.connectUnsupported')}</p>
        )}
        <div className="mt-2 flex flex-wrap gap-2">
          <button
            type="button"
            className={clsx(ACTION_BUTTON_CLASS, 'settings-action-btn--accent')}
            disabled={connectDisabled}
            onClick={() => void pairBrowser(browser)}
          >
            {pairingHere ? <Loader2 size={12} className="animate-spin" /> : <Link2 size={12} />}
            {t('connectorDetails.browserPanel.userBrowsers.connect')}
          </button>
          {browser.browser_installed && (
            <button
              type="button"
              className={ACTION_BUTTON_CLASS}
              aria-expanded={installOpenFor === browser.family}
              onClick={() => setInstallOpenFor((current) => (current === browser.family ? null : browser.family))}
            >
              <Puzzle size={12} />
              {installOpenFor === browser.family
                ? t('connectorDetails.browserPanel.userBrowsers.hideInstall')
                : t('connectorDetails.browserPanel.userBrowsers.showInstall')}
            </button>
          )}
        </div>
        {pairingHere && renderPairingProgress(pairingHere)}
        {installOpenFor === browser.family && renderInstallCard(browser)}
      </div>
    )
  }

  const renderHowItWorks = () => (
    <div className="w-full rounded-lg border border-ide-border p-3" data-testid="browser-user-chrome-how-it-works">
      <div className="flex items-center gap-1.5 text-xs font-semibold text-ide-text">
        <Info size={14} />
        {t('connectorDetails.browserPanel.howItWorks.title')}
      </div>
      <ul className="mt-1 list-disc space-y-1 pl-4 text-[11px] text-ide-text">
        <li>{t('connectorDetails.browserPanel.howItWorks.window')}</li>
        <li>{t('connectorDetails.browserPanel.howItWorks.invisible')}</li>
        <li>{t('connectorDetails.browserPanel.howItWorks.share')}</li>
        <li>{t('connectorDetails.browserPanel.howItWorks.stop')}</li>
        <li>{t('connectorDetails.browserPanel.howItWorks.switch', { runtime: runtimeTitle('user_chrome') })}</li>
      </ul>
    </div>
  )

  const renderOwnerBrowsers = () => {
    const row = findRuntimeRow(availability, 'user_chrome')
    if (!row) return null
    const connection = row.connection ?? null
    const trusts = connection?.trusts ?? []
    const active = activeTrusts(connection)
    const unpaired = (row.browsers ?? []).filter((browser) => !familyHasActiveTrust(connection, browser.family))
    const noteKey = connection ? connectionNoteKey(connection) : 'connectorDetails.browserPanel.connection.notes.unknown'
    const userChromeOff = runtimes !== null && !runtimes.includes('user_chrome')
    // Which browsers are paired is unknown: list them neutrally and hold [연결] until the status is known.
    const pairedUnknown = trustsUnknown(connection)
    // Pairing cannot help where the connector cannot run at all (cloud_strict, several backend processes).
    const connectBlocked = connection?.state === 'unsupported' || pairedUnknown
    return (
      <div className="mt-3 w-full space-y-3" data-testid="browser-owner-browsers">
        {noteKey && (
          <p role="note" className="flex items-start gap-1.5 text-[11px] text-ide-warning" data-testid="browser-connection-note">
            <AlertTriangle size={12} className="mt-0.5 shrink-0" />
            <span>{t(noteKey)}</span>
          </p>
        )}
        {userChromeOff && active.length > 0 && (
          <p role="note" className="text-[11px] text-ide-warning" data-testid="browser-trusts-policy-off">
            {t('connectorDetails.browserPanel.connection.notes.policyOffWithTrusts', { runtime: runtimeTitle('user_chrome') })}
          </p>
        )}
        {connectedWithoutReconnectHelper(connection) && (
          <p role="note" className="flex items-start gap-1.5 text-[11px] text-ide-warning" data-testid="browser-connection-helper-note">
            <AlertTriangle size={12} className="mt-0.5 shrink-0" />
            <span>{t('connectorDetails.browserPanel.connection.notes.connectedHelperBroken')}</span>
          </p>
        )}
        {trusts.length > 0 && (
          <div className="space-y-2" data-testid="browser-trusts">
            <div className="text-[11px] font-semibold text-ide-muted">{t('connectorDetails.browserPanel.trusts.title')}</div>
            {trusts.map((trust) => renderTrust(trust, connection))}
            {active.length > 1 && (
              <p className="text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.trusts.defaultHint')}</p>
            )}
          </div>
        )}
        {unpaired.length > 0 && (
          <div className="space-y-2" data-testid="browser-unpaired-browsers">
            <div className="text-[11px] font-semibold text-ide-muted" data-testid="browser-unpaired-title">
              {t(pairedUnknown ? 'connectorDetails.browserPanel.userBrowsers.titleUnknown' : 'connectorDetails.browserPanel.userBrowsers.title')}
            </div>
            {pairedUnknown && (
              <p className="text-[11px] text-ide-muted" data-testid="browser-connect-waits-for-status">
                {t('connectorDetails.browserPanel.userBrowsers.connectWaitsForStatus')}
              </p>
            )}
            {unpaired.map((browser) => renderUnpairedBrowser(browser, connectBlocked))}
            <div className="space-y-1 text-[11px] text-ide-muted">
              <p>{t('connectorDetails.browserPanel.userBrowsers.installedMeaning')}</p>
              <p>{t('connectorDetails.browserPanel.userBrowsers.unknownMeaning')}</p>
            </div>
          </div>
        )}
        {connectorResult && (
          <p
            role="status"
            data-testid="browser-connector-result"
            data-tone={connectorResult.tone}
            className={clsx('text-[11px]', RESULT_TONE_CLASS[connectorResult.tone])}
          >
            {connectorResult.text}
          </p>
        )}
        {renderHowItWorks()}
      </div>
    )
  }

  const renderRuntimeRow = (runtime: BrowserRuntimeId) => {
    const allowed = Boolean(runtimes?.includes(runtime))
    const title = runtimeTitle(runtime)
    return (
      <div key={runtime} className="settings-row" data-testid={`browser-runtime-row-${runtime}`}>
        <div className={clsx('settings-row-icon', !allowed && 'settings-row-icon--subtle')}>{runtimeIcon(runtime)}</div>
        <div className="settings-row-content">
          <div className="settings-row-title">{title}</div>
          <div className="settings-row-subtitle">{runtimeDescription(runtime)}</div>
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <StatusBadge badge={runtimeBadge(runtime)} testId={`browser-runtime-status-${runtime}`} />
            {runtimes && !allowed && (
              <span className="text-[11px] text-ide-muted" data-testid={`browser-runtime-off-${runtime}`}>
                {t('connectorDetails.browserPanel.runtimes.policyOff')}
              </span>
            )}
          </div>
          {runtime === 'isolated' && availabilityState !== 'loading' && renderIsolatedPicker()}
          {runtime === 'user_chrome' && availabilityState === 'ready' && renderOwnerBrowsers()}
        </div>
        <label className="settings-toggle">
          <input
            type="checkbox"
            checked={allowed}
            disabled={!runtimes || savingRuntimes}
            aria-label={t('connectorDetails.browserPanel.runtimes.toggleLabel', { runtime: title })}
            onChange={(event: ChangeEvent<HTMLInputElement>) => toggleRuntime(runtime, event.target.checked)}
          />
          <span className="settings-toggle-knob" />
        </label>
      </div>
    )
  }

  const downloads = availability?.downloads ?? null
  const downloadLabel = t('connectorDetails.nativePolicyConfig.specs.browser.fields.allow_download_collection.label')
  const assetCaptureLabel = translateNativePolicyActionLabel('asset_capture', locale)
  const allOff = runtimes !== null && runtimes.length === 0
  const policyMismatches = !savingRuntimes && shownAvailabilityRequest > availabilityBeforeSave.current
    ? runtimePolicyMismatches(runtimes, availability)
    : []

  return (
    <div className={clsx('browser-connector-panel space-y-4', embedded && 'pt-0')} data-testid="browser-connector-panel">
      <ConnectorStatusToast
        error={error}
        success={success}
        notice={notice}
        dismissLabel={t('common.close')}
        onDismissError={clearAll}
        onDismissSuccess={clearAll}
        onDismissNotice={clearAll}
      />

      <div className="settings-group" data-testid="browser-panel-scope-notice">
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle"><Info size={16} /></div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('connectorDetails.browserPanel.scopeNotice.title')}</div>
            <div className="settings-row-subtitle">{t('connectorDetails.browserPanel.scopeNotice.body')}</div>
          </div>
        </div>
      </div>

      <NativePolicyConfigPanel
        spec={BROWSER_POLICY_SPEC}
        embedded
        connector={connector}
        delegatedFieldKeys={BROWSER_PANEL_OWNED_POLICY_FIELDS}
      />

      <div className="settings-group" data-testid="browser-runtime-section">
        <div className="settings-group-label flex items-center justify-between gap-2">
          <span>{t('connectorDetails.browserPanel.runtimes.title')}</span>
          <button
            type="button"
            className="btn-icon"
            onClick={() => void refreshAvailability()}
            title={t('connectorDetails.browserPanel.runtimes.refresh')}
            aria-label={t('connectorDetails.browserPanel.runtimes.refresh')}
          >
            <RefreshCw size={12} className={clsx(availabilityState === 'loading' && 'animate-spin')} />
          </button>
        </div>
        <p className="px-4 pb-2 text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.runtimes.subtitle')}</p>

        {runtimesLoadFailed && (
          <div role="alert" className="settings-row settings-row--stacked">
            <div className="settings-row-content">
              <div className="settings-row-subtitle text-ide-error">{t('connectorDetails.browserPanel.feedback.loadFailed')}</div>
            </div>
            <button type="button" className={ACTION_BUTTON_CLASS} onClick={() => void loadRuntimes()}>
              <RotateCcw size={12} />
              {t('connectorDetails.browserPanel.runtimes.retry')}
            </button>
          </div>
        )}

        {availabilityState === 'error' && (
          <div role="note" className="settings-row settings-row--stacked" data-testid="browser-runtime-status-error">
            <div className="settings-row-content">
              <div className="settings-row-subtitle">{t('connectorDetails.browserPanel.runtimes.statusLoadFailed')}</div>
            </div>
            <button type="button" className={ACTION_BUTTON_CLASS} onClick={() => void refreshAvailability()}>
              <RefreshCw size={12} />
              {t('connectorDetails.browserPanel.runtimes.retry')}
            </button>
          </div>
        )}

        {availability && !availability.connector_enabled && (
          <div role="note" className="settings-row settings-row--stacked" data-testid="browser-connector-disabled-note">
            <div className="settings-row-content">
              <div className="settings-row-subtitle text-ide-warning">
                {t('connectorDetails.browserPanel.runtimes.connectorDisabled', {
                  label: t('connectorDetails.nativePolicyConfig.enabled.title'),
                })}
              </div>
            </div>
          </div>
        )}

        {pendingBlockAll && (
          <div role="group" aria-labelledby="browser-block-all-title" className="settings-row settings-row--stacked" data-testid="browser-runtime-block-all-confirm">
            <div className="settings-row-content">
              <div id="browser-block-all-title" className="settings-row-title">{t('connectorDetails.browserPanel.allOff.confirmTitle')}</div>
              <div className="settings-row-subtitle">
                {t('connectorDetails.browserPanel.allOff.confirmBody', { runtime: runtimeTitle(pendingBlockAll) })}
              </div>
            </div>
            <div className="mt-2 flex flex-wrap gap-2">
              <button type="button" className={clsx(ACTION_BUTTON_CLASS, 'text-ide-error')} onClick={() => void applyRuntimes([])}>
                {t('connectorDetails.browserPanel.allOff.confirm')}
              </button>
              <button type="button" className={ACTION_BUTTON_CLASS} onClick={() => setPendingBlockAll(null)}>
                {t('connectorDetails.browserPanel.allOff.cancel')}
              </button>
            </div>
          </div>
        )}

        {allOff && (
          <div role="note" className="settings-row settings-row--stacked" data-testid="browser-runtime-all-off">
            <div className="settings-row-content">
              <div className="settings-row-title text-ide-warning">{t('connectorDetails.browserPanel.allOff.title')}</div>
              <div className="settings-row-subtitle">
                {t('connectorDetails.browserPanel.allOff.body', { label: t('connectorDetails.nativePolicyConfig.enabled.title') })}
              </div>
            </div>
            <button
              type="button"
              className={clsx(ACTION_BUTTON_CLASS, 'settings-action-btn--accent mt-2')}
              disabled={savingRuntimes}
              onClick={() => void applyRuntimes([...BROWSER_RUNTIME_IDS])}
            >
              <RotateCcw size={12} />
              {t('connectorDetails.browserPanel.allOff.restore')}
            </button>
          </div>
        )}

        {policyMismatches.length > 0 && (
          <div role="note" className="settings-row settings-row--stacked" data-testid="browser-runtime-policy-mismatch">
            <div className="settings-row-content">
              <div className="settings-row-title text-ide-warning">{t('connectorDetails.browserPanel.policyMismatch.title')}</div>
              <div className="settings-row-subtitle">{t('connectorDetails.browserPanel.policyMismatch.body')}</div>
              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-ide-text">
                {policyMismatches.map((mismatch) => (
                  <li key={mismatch.runtime}>
                    {t(
                      mismatch.appliedAllowed
                        ? 'connectorDetails.browserPanel.policyMismatch.appliedOn'
                        : 'connectorDetails.browserPanel.policyMismatch.appliedOff',
                      { runtime: runtimeTitle(mismatch.runtime) },
                    )}
                  </li>
                ))}
              </ul>
            </div>
          </div>
        )}

        {BROWSER_RUNTIME_IDS.map((runtime) => renderRuntimeRow(runtime))}

        <p className="px-4 py-2 text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.runtimes.turnedOffNote')}</p>
      </div>

      <div className="settings-group" data-testid="browser-downloads-section">
        <div className="settings-group-label flex items-center gap-1.5">
          <Download size={12} />
          {t('connectorDetails.browserPanel.downloads.title')}
        </div>

        <div className="settings-row">
          <div className="settings-row-content">
            <div className="settings-row-title">{t('connectorDetails.browserPanel.downloads.keptTitle')}</div>
            <div className="settings-row-subtitle">
              {downloads
                ? t('connectorDetails.browserPanel.downloads.kept', { folder: downloads.asset_folder })
                : t('connectorDetails.browserPanel.status.unknown')}
            </div>
            <div className="settings-row-subtitle">
              {t('connectorDetails.browserPanel.downloads.policyHint', { downloadLabel, actionLabel: assetCaptureLabel })}
            </div>
          </div>
        </div>

        <div className="settings-row settings-row--stacked" data-testid="browser-downloads-folder">
          <div className="settings-row-content">
            <div className="settings-row-title">{t('connectorDetails.browserPanel.downloads.runtimeFolderTitle')}</div>
            <div className="settings-row-subtitle">{t('connectorDetails.browserPanel.downloads.runtimeFolder')}</div>
            {downloads?.directory ? (
              <div className="mt-1 break-all font-mono text-[11px] text-ide-text" data-testid="browser-downloads-directory">
                {downloads.directory}
              </div>
            ) : (
              <div className="mt-1 text-[11px] text-ide-muted">
                {availabilityState === 'ready'
                  ? t('connectorDetails.browserPanel.downloads.serverHidden')
                  : t('connectorDetails.browserPanel.status.unknown')}
              </div>
            )}
          </div>
          {downloads?.directory && (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className={ACTION_BUTTON_CLASS}
                disabled={!revealPath || !downloads.directory_exists}
                onClick={() => void openDownloadsFolder(downloads.directory || '')}
              >
                <FolderOpen size={12} />
                {t('connectorDetails.browserPanel.downloads.openFolder')}
              </button>
              <button type="button" className={ACTION_BUTTON_CLASS} onClick={() => void copyText(downloads.directory || '')}>
                <Copy size={12} />
                {t('connectorDetails.browserPanel.downloads.copyPath')}
              </button>
              {!revealPath && (
                <span className="text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.downloads.desktopOnly')}</span>
              )}
              {revealPath && !downloads.directory_exists && (
                <span className="text-[11px] text-ide-muted">{t('connectorDetails.browserPanel.downloads.folderNotYet')}</span>
              )}
            </div>
          )}
        </div>

        <div className="settings-row" role="note" data-testid="browser-downloads-user-chrome-notice">
          <div className="settings-row-icon settings-row-icon--subtle"><UserRound size={16} /></div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('connectorDetails.browserPanel.downloads.userChromeTitle')}</div>
            <div className="settings-row-subtitle">{t('connectorDetails.browserPanel.downloads.userChrome')}</div>
          </div>
        </div>
      </div>
    </div>
  )
}

export default BrowserConnectorPanel
