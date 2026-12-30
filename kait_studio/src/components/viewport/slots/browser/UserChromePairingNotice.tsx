import { CheckCircle2, Link2, Unplug, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useTranslation, type TranslationKey } from '../../../../locales'
import { eventBus, SyncTarget } from '../../../../services/eventBus'

export type UserChromePairingState = 'awaiting_approval' | 'connected' | 'failed' | 'closed'

export interface UserChromePairingNoticeItem {
  sessionId: string
  state: UserChromePairingState
  pairingCode?: string
  reason?: string
  /** The owner's browser the connection opened ("Microsoft Edge"); absent when not chosen yet. */
  browserName?: string
  /** A failure after this call's approval was saved: the owner need not approve again. */
  pairingSaved?: boolean
}

const AUTO_CLOSE_MS: Partial<Record<UserChromePairingState, number>> = { connected: 5000, failed: 15000 }
const STATES = new Set<string>(['awaiting_approval', 'connected', 'failed', 'closed'])
const REASON_KEYS = new Set([
  'browser_user_chrome_pairing_timeout',
  'browser_user_chrome_denied',
  'browser_user_chrome_not_found',
  'browser_user_chrome_unavailable',
  'browser_user_chrome_unsupported_browser',
  'browser_user_chrome_waiting_for_browser',
  'browser_user_chrome_waiting_for_extension',
  'browser_user_chrome_paused_by_owner',
  'browser_user_chrome_extension_reload_required',
  'browser_user_chrome_failed',
  'browser_user_chrome_turned_off',
])
/**
 * Failures the owner has to act on in their browser, shown even when no approval was pending: the
 * first pairing could not start, or a paired browser is closed, stopped, or not reconnecting.
 * Anything else (a session KAIT ended, a refused offer) is the AI's to report, not a toast.
 */
const OWNER_ACTION_REASONS = new Set([
  'browser_user_chrome_pairing_timeout',
  'browser_user_chrome_denied',
  'browser_user_chrome_not_found',
  'browser_user_chrome_unsupported_browser',
  'browser_user_chrome_waiting_for_browser',
  'browser_user_chrome_waiting_for_extension',
  'browser_user_chrome_paused_by_owner',
  'browser_user_chrome_extension_reload_required',
])
const MAX_BROWSER_NAME_CHARS = 40

const text = (value: unknown): string | undefined => (typeof value === 'string' && value.trim() ? value.trim() : undefined)

/** Pairing events carry only display-safe state: never relay URLs or tokens. */
export function parseUserChromePairingEvent(eventType: string, data: unknown): UserChromePairingNoticeItem | null {
  if (eventType !== 'browser_user_chrome_pairing' || !data || typeof data !== 'object') return null
  const record = data as Record<string, unknown>
  const sessionId = text(record['session_id'])
  const state = text(record['state'])
  if (!sessionId || !state || !STATES.has(state)) return null
  const item: UserChromePairingNoticeItem = { sessionId, state: state as UserChromePairingState }
  const pairingCode = text(record['pairing_code'])
  if (pairingCode) item.pairingCode = pairingCode
  const reason = text(record['reason'])
  if (reason) item.reason = reason
  const browserName = text(record['browser_name'])
  if (browserName && browserName.length <= MAX_BROWSER_NAME_CHARS) item.browserName = browserName
  if (record['pairing_saved'] === true && item.state === 'failed') item.pairingSaved = true
  return item
}

/**
 * Whether an event becomes a notice. Standard model: the owner approves a browser once, and every
 * later AI session starts without a prompt, so "connected" and "closed" of an ordinary session are
 * not news. The notice covers the one approval (its code, then its outcome) and the failures that
 * wait on the owner's browser.
 */
export function userChromeNoticeVisible(item: UserChromePairingNoticeItem, approvalWasPending: boolean): boolean {
  if (item.state === 'awaiting_approval') return true
  if (item.state === 'connected') return approvalWasPending
  if (item.state === 'failed') return approvalWasPending || Boolean(item.reason && OWNER_ACTION_REASONS.has(item.reason))
  return false
}

/** Shows the owner the pairing code of their browser (Chrome or Edge) while browser.open(runtime='user_chrome') waits for the one approval. */
export default function UserChromePairingNotice() {
  const { t } = useTranslation()
  const [items, setItems] = useState<UserChromePairingNoticeItem[]>([])
  const timers = useRef(new Map<string, number>())
  // Sessions whose approval page is (or was) open: only their outcome is announced.
  const approvals = useRef(new Set<string>())

  useEffect(() => {
    const pending = timers.current
    const awaiting = approvals.current
    const unsubscribe = eventBus.subscribe(SyncTarget.VIEWPORT, (event) => {
      const item = parseUserChromePairingEvent(event.eventType, event.data)
      if (!item) return
      const approvalWasPending = awaiting.has(item.sessionId)
      if (item.state === 'awaiting_approval') awaiting.add(item.sessionId)
      else awaiting.delete(item.sessionId)
      const previousTimer = pending.get(item.sessionId)
      if (previousTimer) window.clearTimeout(previousTimer)
      pending.delete(item.sessionId)
      if (!userChromeNoticeVisible(item, approvalWasPending)) {
        setItems((previous) => previous.filter((existing) => existing.sessionId !== item.sessionId))
        return
      }
      setItems((previous) => [item, ...previous.filter((existing) => existing.sessionId !== item.sessionId)].slice(0, 3))
      const autoClose = AUTO_CLOSE_MS[item.state]
      if (autoClose) {
        pending.set(item.sessionId, window.setTimeout(() => {
          pending.delete(item.sessionId)
          setItems((previous) => previous.filter((existing) => existing.sessionId !== item.sessionId))
        }, autoClose))
      }
    })
    return () => {
      unsubscribe()
      pending.forEach((timer) => window.clearTimeout(timer))
      pending.clear()
      awaiting.clear()
    }
  }, [])

  if (items.length === 0) return null

  const dismiss = (sessionId: string) => {
    const timer = timers.current.get(sessionId)
    if (timer) window.clearTimeout(timer)
    timers.current.delete(sessionId)
    setItems((previous) => previous.filter((existing) => existing.sessionId !== sessionId))
  }

  const reasonText = (reason: string | undefined, browser: string) => t((reason && REASON_KEYS.has(reason)
    ? `userChromePairing.reasons.${reason}`
    : 'userChromePairing.reasons.unknown') as TranslationKey, { browser })

  return (
    <div data-shell-overlay="user-chrome-pairing" className="pointer-events-none fixed bottom-4 right-4 z-[95] flex w-[380px] max-w-[calc(100vw-2rem)] flex-col gap-2">
      {items.map((item) => {
        const Icon = item.state === 'connected' ? CheckCircle2 : item.state === 'awaiting_approval' ? Link2 : Unplug
        const browser = item.browserName || t('userChromePairing.browserFallback')
        const title = item.state === 'awaiting_approval' ? t('userChromePairing.awaitingTitle', { browser })
          : item.state === 'connected' ? t('userChromePairing.connectedTitle', { browser })
            : item.pairingSaved ? t('userChromePairing.pairedStartFailedTitle', { browser })
              : t('userChromePairing.failedTitle', { browser })
        const message = item.state === 'awaiting_approval' ? t('userChromePairing.awaitingMessage', { code: item.pairingCode || '', browser })
          : item.state === 'connected' ? t('userChromePairing.connectedMessage')
            : item.pairingSaved ? `${reasonText(item.reason, browser)} ${t('userChromePairing.pairingKept')}`
              : reasonText(item.reason, browser)
        return (
          <div
            key={item.sessionId}
            role="status"
            aria-live="polite"
            data-testid="user-chrome-pairing-notice"
            data-state={item.state}
            className="pointer-events-auto panel-theme-stable rounded-lg border border-ide-border bg-ide-bg/96 px-3 py-2"
          >
            <div className="flex items-start gap-2">
              <Icon size={16} className="mt-0.5 shrink-0 text-ide-text" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <div className="text-xs font-semibold text-ide-text">{title}</div>
                {item.state === 'awaiting_approval' && item.pairingCode ? (
                  <div data-testid="user-chrome-pairing-code" className="my-1 font-mono text-lg font-semibold tracking-widest text-ide-text">
                    {item.pairingCode}
                  </div>
                ) : null}
                {message ? <div className="text-[11px] text-ide-muted">{message}</div> : null}
              </div>
              <button
                type="button"
                onClick={() => dismiss(item.sessionId)}
                className="rounded p-1 hover:text-ide-text"
                aria-label={t('userChromePairing.dismiss')}
              >
                <X size={14} aria-hidden="true" />
              </button>
            </div>
          </div>
        )
      })}
    </div>
  )
}
