import { readToolResultFields } from './compactToolEnvelope'

export interface BrowserAuthPrompt {
  challenge_id: string
  kind: 'otp' | 'login' | 'official_login' | 'managed_login'
  origin: string
  viewport_id?: string
  browser_session_id?: string
  target_id?: string
  target_generation?: number
}

export const isBrowserAuthId = (id: unknown): id is string =>
  typeof id === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)

const isBrowserLoginLocator = (value: unknown): value is string =>
  typeof value === 'string' && /^[A-Za-z0-9_.:-]{1,256}$/.test(value)

export const BROWSER_LOGIN_FOCUS_EVENT = 'kait:focus-managed-browser-login'
export const RESPONSE_LOGIN_READY_EVENT = 'response_login_offer_ready'
export type ResponseLoginReady = { sessionId: string; executionId: string; turnId: string }
export type BrowserLoginFocus = Pick<BrowserAuthPrompt, 'viewport_id' | 'browser_session_id' | 'target_id' | 'target_generation'> & {
  accept: (selection: Promise<boolean>) => void
}

export function readManagedLoginOfferId(toolName: unknown, result: unknown): string | undefined {
  if (toolName !== 'browser_login_input') return undefined
  const data = readToolResultFields(result, 'browser_login_input')
  return data?.status === 'offered' && isBrowserAuthId(data.request_id) ? data.request_id : undefined
}

export type ResponseLoginOfferAnchor = { executionId: string; turnId?: string; origin: string }

export function readManagedLoginOffer(value: unknown, sessionId: string, requestId?: string, anchor?: ResponseLoginOfferAnchor) {
  if (!value || typeof value !== 'object') return undefined
  const row = value as Record<string, unknown>
  const protectedOffer = row.lifecycle === 'protected_offer_v1'
  if ((!protectedOffer && row.lifecycle !== 'async_offer_v1') || row.interrupt_type !== 'browser_auth' ||
      row.session_id !== sessionId || !isBrowserAuthId(row.request_id) ||
      (requestId !== undefined && row.request_id !== requestId) || !isBrowserAuthId(row.execution_id)) return undefined
  const responseMedia = row.presentation === 'assistant_response'
  if (responseMedia !== Boolean(anchor) || (anchor && (row.execution_id !== anchor.executionId ||
      (anchor.turnId && row.turn_id !== anchor.turnId)))) return undefined
  const prompt = parseBrowserAuthPrompt(row.browser_auth)
  const renewable = protectedOffer && responseMedia && row.input_mode === 'renewable_save_v1'
  const expiresAt = typeof row.expires_at === 'string' ? Date.parse(row.expires_at) : NaN
  // A protected card is an input window into the durable vault, not a transaction: the backend
  // never expires it, so a published timestamp must not become a frontend deadline.
  if (!prompt || (!protectedOffer && !Number.isFinite(expiresAt)) || (anchor && prompt.origin !== anchor.origin) || (protectedOffer
    ? prompt.kind !== 'login' || !prompt.origin.startsWith('https://')
    : prompt.kind !== 'managed_login')) return undefined
  const status = row.status
  if (status !== 'pending' && status !== 'verified' && status !== 'cancelled' && status !== 'expired' && status !== 'unavailable' &&
      !(protectedOffer && (status === 'preparing' || status === 'checking' || (responseMedia && status === 'saved')))) return undefined
  return { prompt, expiresAt: protectedOffer ? undefined : expiresAt, renewable, status, executionId: row.execution_id, requestId: row.request_id }
}
export function readManagedLoginSettlement(toolName: unknown, result: unknown): 'verified' | 'cancelled' | undefined {
  if (toolName !== 'browser_login_input') return undefined
  try {
    const data = typeof result === 'string' ? JSON.parse(result) : result
    const receipt = data?.settlement
    if (!receipt || Object.keys(receipt).length !== 3 || receipt.kind !== 'managed_login' ||
      receipt.origin !== 'https://github.com' || data.status !== receipt.status) return undefined
    return receipt.status === 'verified' || receipt.status === 'cancelled' ? receipt.status : undefined
  } catch { return undefined }
}
export function parseBrowserAuthPrompt(value: unknown): BrowserAuthPrompt | undefined {
  if (!value || typeof value !== 'object') return undefined
  const { challenge_id, kind, origin, viewport_id, browser_session_id, target_id, target_generation } = value as Partial<BrowserAuthPrompt>
  if (!isBrowserAuthId(challenge_id) || (kind !== 'otp' && kind !== 'login' && kind !== 'official_login' && kind !== 'managed_login') || typeof origin !== 'string') return undefined
  try {
    const url = new URL(origin)
    if (url.origin !== origin || (url.protocol !== 'https:' && url.protocol !== 'http:')) return undefined
    if (url.protocol === 'http:' && !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) return undefined
    if ((kind === 'official_login' || kind === 'managed_login') && origin !== 'https://github.com') return undefined
    if (kind === 'managed_login') {
      if (!isBrowserAuthId(viewport_id) || !isBrowserLoginLocator(browser_session_id) ||
        !browser_session_id.startsWith('browser:') || !isBrowserLoginLocator(target_id) ||
        !Number.isSafeInteger(target_generation) || Number(target_generation) < 1) return undefined
      return { challenge_id, kind, origin, viewport_id, browser_session_id, target_id, target_generation }
    }
    return { challenge_id, kind, origin }
  } catch { return undefined }
}

export function preserveOfficialLoginCards<T>(canonical: T[], previous: unknown): T[] {
  if (!Array.isArray(previous)) return canonical
  const loginCard = (block: unknown) => {
    if (!block || typeof block !== 'object') return undefined
    const { type, browser_auth } = block as { type?: unknown; browser_auth?: unknown }
    if (type !== 'hitl_request') return undefined
    const prompt = parseBrowserAuthPrompt(browser_auth)
    if (prompt?.kind === 'official_login') return { prompt, status: 'not_accepted' }
    // Managed settlement is reconstructed by its canonical tool result, not by live state.
    return undefined
  }
  const seen = new Set(canonical.map(block => loginCard(block)?.prompt.challenge_id).filter(Boolean))
  const cards: unknown[] = []
  for (const block of previous) {
    const card = loginCard(block)
    if (!card || seen.has(card.prompt.challenge_id)) continue
    seen.add(card.prompt.challenge_id)
    cards.push({ type: 'hitl_request', browser_auth: card.prompt, status: card.status })
  }
  return cards.length ? [...canonical, ...cards as T[]] : canonical
}