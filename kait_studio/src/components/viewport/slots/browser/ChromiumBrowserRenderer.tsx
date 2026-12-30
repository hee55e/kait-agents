/**
 * ChromiumBrowserRenderer - canonical desktop-attached Chromium viewport renderer
 *
 * Provides real browser experience with:
 * - Native rendering (no screenshot streaming)
 * - Login persistence via session partition
 * - Full mouse/keyboard interaction
 * - iframe-like responsiveness
 * - AI control support via IPC + WebSocket bridge
 *
 * Requires the KAIT Desktop shell bridge for the visible Chromium runtime.
 */
import { useState, useCallback, useRef, useEffect, useMemo, useSyncExternalStore, memo, type FormEvent, type MouseEvent as ReactMouseEvent } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  RotateCw,
  Home,
  ExternalLink,
  Loader2,
  User,
  Save,
  Camera,
  ClipboardCheck,
  Crop,
  X,
  Trash2,
  Shield,
  ShieldOff,
  VenetianMask,
  Languages,
  Ban,
  Puzzle,
  History,
  Settings,
} from 'lucide-react'
import apiClient from '../../../../api/client'
import { readStartupAuthToken } from '../../../../services/startupAuth'
import useTranslation from '../../../../locales'
import useStore from '../../../../stores/useStore'
import { buildRuntimeWebSocketUrl } from '../../../../utils/runtimeOrigin'
import BrowserBindingBubble from './BrowserBindingBubble'
import BrowserBookmarkBar from './BrowserBookmarkBar'
import BrowserTabStrip from './BrowserTabStrip'
import BrowserExtensionRegistryPanel from './BrowserExtensionRegistryPanel'
import BrowserStoreExtensionsPanel, {
  BrowserPinnedExtensionIcons,
  useStoreExtensions,
} from './BrowserStoreExtensionsPanel'
import BrowserSettingsModal from './BrowserSettingsModal'
import BrowserSecureNetworkPanel from './BrowserSecureNetworkPanel'
import BrowserSettingsPage from './BrowserSettingsPage'
import KaitBrowserStartPage from './KaitBrowserStartPage'
import { useRetainedBrowserTabs } from './useRetainedBrowserTabs'
import { BROWSER_LOGIN_FOCUS_EVENT, type BrowserLoginFocus } from '../../../chat/contracts/browserAuth'
import {
  DEFAULT_BROWSER_LANDING_URL,
  isKaitBrowserHomeUrl,
  isKaitBrowserSettingsUrl,
  toKaitBrowserDisplayTitle,
  toKaitBrowserDisplayUrl,
  toKaitBrowserNavigationUrl,
} from './browserDefaults'
import { shouldApplyRequestedBrowserUrl } from './browserNavigationSync'
import { waitForStableCaptureContext } from './captureReadiness'
import {
  WEBVIEW_GUEST_SURFACE_BACKGROUND,
  WEBVIEW_GUEST_SURFACE_COLOR_SCHEME,
  syncAttachedWebviewElementSize,
} from './webviewSizing'
import {
  normalizeCanvasBindMode,
  resolveAuthUserProfileId,
  withCanvasViewportBindingConfig,
} from '../../canvasBinding'
import {
  buildViewportAuthorityState,
  buildViewportSessionAuthoritySignature,
  deriveViewportAuthorityContract,
} from '../../viewportAuthorityProfile'
import {
  BROWSER_CONTROL_STATE_KEY,
  deriveBrowserControlFromSubscription,
} from '../../browserControlProjection'
import { useViewportLocalBinding } from '../../ViewportLocalProvider'
import {
  BROWSER_BINDING_APPLY_EVENT,
  BROWSER_BINDING_REQUEST_EVENT,
  type BrowserBindingApplyDetail,
  type BrowserBindingInlineAttachment,
  type BrowserBindingRequestDetail,
} from '../../../binding/events'
import { buildBrowserBindingApplyScript } from '../../../binding/browserApply'
import { fetchBrowserRuntimeContext } from '../../../binding/browserContext'
import { buildBrowserChatContextCandidate } from './contextAuthoring'
import {
  getInjectedPageTranslationState,
  restoreTranslatedPageInWebview,
  translatePageInWebview,
} from './pageTranslationInjection'
import BrowserControlOverlay from './control-presence/BrowserControlOverlay'
import {
  EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT,
  parseBrowserControlPresenceEvent,
  reduceBrowserControlPresenceSnapshot,
  resolveBackgroundActivityTargetId,
  type BrowserControlPresenceEvent,
  type BrowserControlPointerPhase,
  type BrowserControlPointerUpdate,
  type BrowserControlPresenceSnapshot,
} from './control-presence/types'
import type { AiVisualIdentity } from '../../../../api/aiCore.contract'
import type { ViewportPresentation } from '../../viewportPresentation'

import {
  createViewportSessionAuthoritySnapshot,
  resolveViewportSessionAuthoritySnapshot,
  type ViewportSessionAuthoritySnapshot,
} from '../../viewportSessionAuthority'

// =============================================================================
// Types (KaitDesktopAPI is defined globally in types/global.d.ts)
// =============================================================================

/** Browser state for UI */
interface BrowserUIState {
  url: string
  title: string
  canGoBack: boolean
  canGoForward: boolean
  isLoading: boolean
  isSecure: boolean
  faviconUrl: string
}

function mergeBrowserUiStateIfChanged(
  current: BrowserUIState,
  patch: Partial<BrowserUIState>
): BrowserUIState {
  let didChange = false
  for (const [key, value] of Object.entries(patch) as Array<[keyof BrowserUIState, BrowserUIState[keyof BrowserUIState]]>) {
    if (!Object.is(current[key], value)) {
      didChange = true
      break
    }
  }

  if (!didChange) {
    return current
  }

  return { ...current, ...patch }
}

interface BrowserTranslationState {
  effectiveEnabled: boolean
  translated: boolean
  targetLanguage: string
  detectedLanguage: string
  sourceLanguage: string
  currentPageLanguage: string
  autoTranslate: boolean
  currentUrl: string
  originalUrl: string | null
  translatedUrl: string | null
  hostname: string
  alwaysTranslate: boolean
  neverTranslate: boolean
  canTranslate: boolean
  canRestore: boolean
  reason: string
}

interface BrowserContentBlockingState {
  hostname: string
  effectiveEnabled: boolean
  pausedForSite: boolean
  activeOnSite: boolean
  siteBlockedRequestCount: number
  reason: string
}

interface BrowserRegionCaptureState {
  active: true
  dragging: boolean
  startX: number
  startY: number
  currentX: number
  currentY: number
}

interface BrowserCaptureRegionRect {
  x: number
  y: number
  width: number
  height: number
}

function resolveBrowserCaptureSelectionRect(state: BrowserRegionCaptureState | null): BrowserCaptureRegionRect | null {
  if (!state) return null
  const x = Math.min(state.startX, state.currentX)
  const y = Math.min(state.startY, state.currentY)
  const width = Math.abs(state.currentX - state.startX)
  const height = Math.abs(state.currentY - state.startY)
  if (width <= 0 || height <= 0) return null
  return { x, y, width, height }
}

interface AIIdentityLike {
  id?: string
  ai_instance_id?: string
  name?: string | null
  profile_image_url?: string | null
  visual_identity?: AiVisualIdentity | null
}

/** Instance from UniversalViewport */
interface ViewportInstance {
  id: string
  type: string
  title: string
  state?: Record<string, unknown>
  sessionId?: string | null
}

/** ChromiumBrowserRenderer props */
export interface ChromiumBrowserRendererProps {
  instance?: ViewportInstance
  isActive?: boolean
  initialUrl?: string
  profileName?: string
  canvasNodeId?: string
  canvasBindMode?: 'global' | 'pinned'
  canvasTargetAiId?: string
  canvasTargetAiName?: string
  presentation?: ViewportPresentation
}

// =============================================================================
// Helpers
// =============================================================================

/** Check if running in Electron */
function isElectron(): boolean {
  return typeof window !== 'undefined' && !!window.kaitDesktop?.isElectron
}

/** Get Electron API */
function getElectronAPI(): KaitDesktopAPI | null {
  if (!isElectron()) return null
  return (window as any).kaitDesktop
}

/** Get WebSocket URL for AI control */
async function getWebSocketUrl(
  viewportId: string,
  bindMode: 'global' | 'pinned',
  ownerProfileId?: string,
  boundAiId?: string,
  userId?: string
): Promise<string> {
  const normalizedOwnerProfileId = String(ownerProfileId || '').trim()
  const normalizedBoundAiId = String(boundAiId || '').trim()
  const query = new URLSearchParams()
  query.set('bind_mode', bindMode)
  if (normalizedOwnerProfileId) {
    query.set('owner_id', normalizedOwnerProfileId)
  }
  if (normalizedBoundAiId) {
    query.set('bound_ai_id', normalizedBoundAiId)
  }
  const queryString = query.toString()
  const suffix = queryString ? `?${queryString}` : ''

  // In Electron, get the actual engine URL from the app
  const api = getElectronAPI()
  if (api) {
    try {
      const appInfo = await api.getAppInfo()
      const engineUrl = appInfo.engineUrl || window.location.origin || 'http://127.0.0.1'
      // Convert http(s) to ws(s)
      const wsUrl = engineUrl.replace(/^http/, 'ws')
      return `${wsUrl}/api/v1/chromium-browser/${viewportId}/control${suffix}`
    } catch (err) {
      console.error('[ChromiumBrowser] Failed to get app info:', err)
    }
  }
  // Fallback
  return buildRuntimeWebSocketUrl(`/api/v1/chromium-browser/${viewportId}/control${suffix}`)
}

function toBrowserTabTitle(pageTitle: string, pageUrl: string): string {
  const trimmedTitle = String(pageTitle || '').trim()
  if (trimmedTitle) {
    return trimmedTitle
  }
  try {
    const parsed = new URL(pageUrl)
    if (parsed.hostname) {
      return parsed.hostname
    }
  } catch {
    // Ignore invalid URL fallbacks.
  }
  return 'Browser'
}

function normalizeAIIdentityId(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeViewportStateText(state: Record<string, unknown> | null, key: string): string | undefined {
  if (!state) return undefined
  const value = state[key]
  if (typeof value !== 'string') return undefined
  const normalized = value.trim()
  return normalized || undefined
}

function isTranslationRuntimeUnavailableError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error || '')
  return /TWP page runtime did not initialize in time/i.test(message)
}

function logTranslationRuntimeUnavailable(context: string, error: unknown): void {
  console.debug(`[ChromiumBrowser] ${context}: translation runtime unavailable`, error)
}

function toAIControlEventLabel(commandType: string): string {
  switch (commandType) {
    case 'navigate':
      return 'Navigating'
    case 'click':
    case 'double_click':
      return 'Clicking'
    case 'type':
      return 'Typing'
    case 'key':
      return 'Key input'
    case 'scroll':
      return 'Scrolling'
    case 'go_back':
      return 'Going back'
    case 'go_forward':
      return 'Going forward'
    case 'reload':
      return 'Reloading'
    case 'screenshot':
      return 'Capturing'
    case 'get_state':
      return 'Syncing'
    case 'list_targets':
      return 'Inspecting tabs'
    case 'execute':
      return 'Executing'
    case 'upload':
      return 'Uploading'
    case 'set_viewport_profile':
    case 'resize':
      return 'Setting viewport'
    case 'dialog_accept':
      return 'Accepting dialog'
    case 'dialog_dismiss':
      return 'Dismissing dialog'
    case 'click_and_collect_download':
      return 'Downloading'
    default:
      return 'Working'
  }
}

function toFiniteBrowserPointValue(value: unknown): number | null {
  const numeric = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : Number.NaN
  return Number.isFinite(numeric) ? numeric : null
}

function readBrowserPoint(params: Record<string, unknown>): { x: number; y: number } | null {
  const point = params.point && typeof params.point === 'object' && !Array.isArray(params.point)
    ? params.point as Record<string, unknown>
    : null
  const x = toFiniteBrowserPointValue(params.x ?? point?.x)
  const y = toFiniteBrowserPointValue(params.y ?? point?.y)
  return x === null || y === null ? null : { x, y }
}

function readBrowserCoordinateSpace(params: Record<string, unknown>): string | undefined {
  const value = params.coordinate_space ?? params.coordinateSpace
  if (typeof value !== 'string') return undefined
  const normalized = value.trim()
  return normalized || undefined
}

function readBrowserBasisFrameId(params: Record<string, unknown>): string | undefined {
  const point = params.point && typeof params.point === 'object' && !Array.isArray(params.point)
    ? params.point as Record<string, unknown>
    : null
  const value = params.basis_frame_id ?? params.basisFrameId ?? point?.basis_frame_id ?? point?.basisFrameId
  if (typeof value !== 'string') return undefined
  const normalized = value.trim()
  return normalized || undefined
}

function resolveLocalCommandPointerPhase(commandType: string): BrowserControlPointerPhase | null {
  switch (commandType) {
    case 'click':
    case 'double_click':
    case 'click_and_collect_download':
      return 'click'
    case 'mousemove':
      return 'move'
    case 'mousedown':
      return 'down'
    case 'mouseup':
      return 'up'
    case 'mousewheel':
    case 'scroll':
      return 'scroll'
    case 'drag_and_drop':
      return 'drag'
    default:
      return null
  }
}

function buildLocalBrowserPointerEvent({
  command,
  browserSessionId,
  viewportId,
  operatorAiId,
  operatorLabel,
}: {
  command: BrowserCommand
  browserSessionId: string | null
  viewportId: string | null
  operatorAiId: string | null
  operatorLabel: string | null
}): BrowserControlPointerUpdate | null {
  const phase = resolveLocalCommandPointerPhase(command.command_type)
  if (!phase) return null
  const params = command.params && typeof command.params === 'object' && !Array.isArray(command.params)
    ? command.params
    : {}
  const point = readBrowserPoint(params)
  if (!point) return null
  const basisFrameId = readBrowserBasisFrameId(params)
  if (!basisFrameId) return null
  const now = new Date().toISOString()
  const sessionId = browserSessionId || viewportId || command.viewport_id || command.command_id
  const surfaceViewportId = viewportId || command.viewport_id || browserSessionId || 'browser'
  return {
    type: 'browser_control_pointer_update',
    event_id: `local-${command.command_id || command.command_type}-${Date.now()}`,
    browser_session_id: sessionId,
    viewport_id: surfaceViewportId,
    action_id: command.command_id,
    operator_kind: 'ai',
    ...(operatorAiId ? { operator_ai_id: operatorAiId } : {}),
    ...(operatorLabel ? { operator_label: operatorLabel } : {}),
    timestamp: now,
    coordinate_space: 'viewport_css',
    basis_frame_id: basisFrameId,
    x: point.x,
    y: point.y,
    phase,
    action_kind: phase === 'scroll' ? 'scroll' : phase === 'drag' ? 'drag' : command.command_type === 'mousemove' ? 'mousemove' : 'click',
  }
}

const PAGE_TRANSLATION_EXTENSION_ID = 'page_translation'
const CONTENT_BLOCKING_EXTENSION_ID = 'content_blocking'

const BILINGUAL_TRANSLATION_TARGETS: Record<string, string> = {
  en: 'ko',
  ko: 'en',
}

function normalizeTranslationLanguage(value: unknown, fallback = ''): string {
  const normalized = String(value || '').trim().toLowerCase().replace(/_/g, '-')
  if (!normalized) return fallback
  const [primary] = normalized.split('-')
  return primary || fallback
}

export function resolveBrowserTranslationTarget(
  sourceLanguage: unknown,
  requestedTargetLanguage: unknown,
  fallbackTargetLanguage = 'ko'
): string {
  const requestedTarget = normalizeTranslationLanguage(requestedTargetLanguage, fallbackTargetLanguage)
  const source = normalizeTranslationLanguage(sourceLanguage, '')
  if (source && source === requestedTarget && BILINGUAL_TRANSLATION_TARGETS[source]) {
    return BILINGUAL_TRANSLATION_TARGETS[source]
  }
  return requestedTarget || fallbackTargetLanguage
}

export function shouldAutoTranslateBrowserPage({
  effectiveEnabled,
  canTranslate,
  translated,
  neverTranslate,
  alwaysTranslate,
  sourceLanguage,
  targetLanguage,
}: {
  effectiveEnabled: boolean
  canTranslate: boolean
  translated: boolean
  neverTranslate: boolean
  alwaysTranslate: boolean
  sourceLanguage?: string
  targetLanguage?: string
}): boolean {
  if (!effectiveEnabled || !canTranslate || translated || neverTranslate) return false
  return alwaysTranslate === true
}

export function resolveAIControlStatusLabel({
  aiActivityLabel,
  browserIsLoading,
  aiRegistered,
  wsConnected,
}: {
  aiActivityLabel?: string | null
  browserIsLoading: boolean
  aiRegistered: boolean
  wsConnected: boolean
}): string {
  if (aiActivityLabel) return aiActivityLabel
  if (wsConnected) return browserIsLoading ? 'Loading' : 'Ready'
  if (aiRegistered) return 'Connecting AI bridge'
  if (browserIsLoading) return 'Loading'
  return 'Standby'
}

function toFirstFaviconUrl(event: { favicons?: unknown }): string | null {
  const favicons = Array.isArray(event.favicons) ? event.favicons : []
  for (const favicon of favicons) {
    if (typeof favicon === 'string' && favicon.trim()) {
      return favicon.trim()
    }
  }
  return null
}

/** Browser command from backend */
interface BrowserCommand {
  command_id: string
  command_type: string
  viewport_id: string
  params?: Record<string, unknown>
  operator_ai_id?: string
  operator_label?: string
}

interface AIBrowserRuntimeState {
  url: string
  title: string
  canGoBack: boolean
  canGoForward: boolean
  isLoading: boolean
}

type BrowserCommandResponse = {
  success: boolean
  data?: Record<string, unknown>
  error?: string
}

type BrowserSessionIdentity = ViewportSessionAuthoritySnapshot & {
  sessionId: string | null
  viewportId: string | null
}

type BrowserSessionRestoreResult =
  | { status: 'restored'; identity: BrowserSessionIdentity }
  | { status: 'not_found' }
  | { status: 'blocked' }

function normalizeBrowserIdentityText(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function isScopedChromiumBrowserSessionId(value: string | null | undefined): boolean {
  const normalized = normalizeBrowserIdentityText(value)
  return Boolean(normalized && normalized.startsWith('chromium_browser:'))
}

function resolveBrowserViewportIdCandidate(...values: unknown[]): string | null {
  for (const value of values) {
    const normalized = normalizeBrowserIdentityText(value)
    if (!normalized || isScopedChromiumBrowserSessionId(normalized)) continue
    return normalized
  }
  return null
}

function extractBrowserViewportIdFromSessionInfo(info: {
  config?: Record<string, unknown>
  state?: Record<string, unknown>
} | null | undefined): string | null {
  if (!info || typeof info !== 'object') {
    return null
  }
  const config = info.config && typeof info.config === 'object'
    ? info.config as Record<string, unknown>
    : null
  const state = info.state && typeof info.state === 'object'
    ? info.state as Record<string, unknown>
    : null
  return resolveBrowserViewportIdCandidate(
    config?.viewport_id,
    state?.viewport_id,
  )
}

function resolveBrowserViewportIdFromSessionInfo(
  info: {
    session_id?: string | null
    config?: Record<string, unknown>
    state?: Record<string, unknown>
  } | null | undefined,
  fallbackViewportId: string | null,
): string | null {
  const extractedViewportId = extractBrowserViewportIdFromSessionInfo(info)
  const normalizedSessionId = normalizeBrowserIdentityText(info?.session_id)
  if (
    extractedViewportId &&
    normalizedSessionId &&
    extractedViewportId === normalizedSessionId &&
    fallbackViewportId
  ) {
    return fallbackViewportId
  }
  return extractedViewportId || fallbackViewportId
}

function isViewportSessionNotFoundError(error: unknown): boolean {
  const status = Number((error as { response?: { status?: unknown } } | null)?.response?.status || 0)
  if (status === 404) return true
  const message = error instanceof Error ? error.message.trim().toLowerCase() : String(error || '').trim().toLowerCase()
  return message.includes('session not found')
}

function resolveExactSameUserChromiumSessionIdentity(
  info: Awaited<ReturnType<typeof apiClient.getSessionInfo>>,
  targetSessionId: string,
  expectedViewportId: string,
  authenticatedUserId: string,
): BrowserSessionIdentity | null {
  const normalizedTargetSessionId = normalizeBrowserIdentityText(targetSessionId)
  const normalizedResponseSessionId = normalizeBrowserIdentityText(info.session_id)
  const normalizedAuthenticatedUserId = normalizeBrowserIdentityText(authenticatedUserId)
  const normalizedResponseUserId = normalizeBrowserIdentityText(info.user_id)
  const resolvedViewportId = extractBrowserViewportIdFromSessionInfo(info)

  if (
    !normalizedTargetSessionId ||
    normalizedResponseSessionId !== normalizedTargetSessionId ||
    !normalizedAuthenticatedUserId ||
    normalizedResponseUserId !== normalizedAuthenticatedUserId ||
    info.slot_type !== 'chromium_browser' ||
    resolvedViewportId !== expectedViewportId
  ) {
    return null
  }

  return {
    sessionId: normalizedResponseSessionId,
    viewportId: resolvedViewportId,
    ...resolveViewportSessionAuthoritySnapshot(
      info,
      createViewportSessionAuthoritySnapshot(),
    ),
  }
}

export function shouldIgnoreLateLoadingPulse(
  currentUrl: string | null | undefined,
  locallyReadyUrl: string | null | undefined,
  mainFrameLoading: boolean | null
): boolean {
  const normalizedCurrentUrl = String(currentUrl || '').trim()
  const normalizedLocallyReadyUrl = String(locallyReadyUrl || '').trim()
  return Boolean(
    normalizedCurrentUrl &&
    normalizedLocallyReadyUrl &&
    normalizedCurrentUrl === normalizedLocallyReadyUrl &&
    mainFrameLoading === false
  )
}

export function resolveRestoredReadyStateAction(
  mainFrameLoading: boolean | null
): 'sync_loaded' | 'wait_for_load' | 'retry_snapshot' {
  if (mainFrameLoading === false) {
    return 'sync_loaded'
  }
  if (mainFrameLoading === true) {
    return 'wait_for_load'
  }
  return 'retry_snapshot'
}

function normalizeBrowserCommandResponse(
  response: Record<string, unknown> | null | undefined
): BrowserCommandResponse {
  const payload = response && typeof response === 'object' ? response : {}
  const explicitData =
    payload.data && typeof payload.data === 'object' && !Array.isArray(payload.data)
      ? { ...(payload.data as Record<string, unknown>) }
      : {}
  const passthroughData = Object.fromEntries(
    Object.entries(payload).filter(([key]) => !['success', 'error', 'data'].includes(key))
  )
  const data = { ...passthroughData, ...explicitData }

  return {
    success: payload.success === true,
    ...(typeof payload.error === 'string' && payload.error.trim()
      ? { error: payload.error }
      : {}),
    ...(Object.keys(data).length > 0 ? { data } : {}),
  }
}

const browserSessionBootstrapPromises = new Map<string, Promise<BrowserSessionIdentity | null>>()

function buildBrowserSessionBootstrapKey(params: {
  preferredSessionId: string | null
  instanceId: string | null
  ownerProfileId: string | null
  bindingSignature: string
}): string {
  return [
    params.preferredSessionId || '',
    params.instanceId || '',
    params.ownerProfileId || '',
    params.bindingSignature,
  ].join('::')
}

async function runSharedBrowserSessionBootstrap(
  key: string,
  task: () => Promise<BrowserSessionIdentity | null>
): Promise<BrowserSessionIdentity | null> {
  const existing = browserSessionBootstrapPromises.get(key)
  if (existing) {
    return existing
  }

  const nextPromise = Promise.resolve()
    .then(task)
    .finally(() => {
      if (browserSessionBootstrapPromises.get(key) === nextPromise) {
        browserSessionBootstrapPromises.delete(key)
      }
    })

  browserSessionBootstrapPromises.set(key, nextPromise)
  return nextPromise
}

// Custom Incognito New Tab Page (Chrome-like)
const INCOGNITO_HTML = `<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style> body { background-color: #202124; color: #f1f3f4; font-family: 'Segoe UI', Roboto, Helvetica, sans-serif; height: 100vh; margin: 0; display: flex; justify-content: center; align-items: center; user-select: none; }.container { max-width: 680px; padding: 20px; }.header { display: flex; gap: 20px; align-items: flex-start; margin-bottom: 30px; }.icon-circle { width: 48px; height: 48px; border-radius: 50%; background: #3c4043; display: flex; align-items: center; justify-content: center; flex-shrink: 0; }.icon-circle svg { width: 30px; height: 30px; fill: #9aa0a6; } h1 { font-size: 24px; font-weight: 400; margin: 0 0 10px 0; } p { color: #bdc1c6; font-size: 14px; line-height: 20px; margin: 0; }.content { display: flex; gap: 40px; }.section { flex: 1; }.section h2 { font-size: 14px; font-weight: 500; color: #fff; margin: 0 0 10px 0; } ul { list-style: none; padding: 0; margin: 0; } li { color: #9aa0a6; font-size: 13px; line-height: 20px; margin-bottom: 8px; position: relative; padding-left: 16px; } li::before { content: "•"; position: absolute; left: 0; color: #9aa0a6; }.notice { background: #3c4043; border-radius: 4px; padding: 12px 16px; margin-top: 30px; display: flex; align-items: center; gap: 12px; }.notice-text { color: #9aa0a6; font-size: 13px; }.switch-btn { margin-top: 20px; padding: 8px 16px; background: #8ab4f8; color: #202124; border: none; border-radius: 4px; cursor: pointer; font-weight: 500; }.switch-btn:hover { background: #aecbfa; }
</style>
</head>
<body> <div class="container"> <div class="header"> <div class="icon-circle"> <!-- Venetian Mask Icon --> <svg viewBox="0 0 24 24"><path d="M21.58 14.07c-1.39-2.31-3.6-3.8-6.14-4.07l2.87-2.87C17.29 8.16 16.5 6.5 16.5 6.5s-1.66.79-2.13 2.31l-2.09 2.1c-.09 0-.19-.01-.28-.01s-.18 0-.27.01l-2.09-2.1C9.16 7.29 7.5 6.5 7.5 6.5s-.79 1.66.63 2.13l2.87 2.87C8.46 11.75 6.25 13.24 4.86 15.55c-1.3 2.16-1.14 4.19-.08 5.16.89.81 2.39.81 3.73.12 1.66-.86 2.66-2.5 2.66-2.5s1 1.64 2.66 2.5c1.34.69 2.84.69 3.73-.12 1.06-.97 1.22-3 1.02-6.64zm-10.74 3.19c-.87.45-1.74.48-2.33.26-.6-.22-.72-.82-.23-1.63 1.04-1.73 2.92-2.79 5.09-2.79.22 0.43.01.64.03-1.45 1.16-2.52 2.76-3.17 4.13zm8.32.26c-.59.22-1.46.19-2.33-.26-.65-1.36-1.72-2.97-3.17-4.13.21-.02.43-.03.64-.03 2.17 0 4.05 1.06 5.09 2.79.49.81.37 1.41-.23 1.63z"/></svg> </div> <div> <h1>You are in Incognito mode</h1> <p>Now you can browse privately. Other people using this device cannot see your activity.</p> </div> </div> <div class="content"> <div class="section"> <h2>What Chrome does not save:</h2> <ul> <li>Browsing history</li> <li>Cookies and site data</li> <li>Information entered in forms</li> </ul> </div> <div class="section"> <h2>Your activity might still be visible to:</h2> <ul> <li>Websites you visit</li> <li>Your employer or school</li> <li>Your internet service provider</li> </ul> </div> </div> <div class="notice"> <div class="notice-text"> Third-party cookies are blocked. You can grant site-level cookie access if needed. </div> </div> </div>
</body>
</html>`

const AI_BROWSER_STATE_SYNC_WINDOW_MS = 1200
const AI_BROWSER_STATE_SYNC_INTERVAL_MS = 120
const AI_BROWSER_RENDERER_SCREENSHOT_TIMEOUT_DEFAULT_MS = 6000
const AI_BROWSER_RENDERER_SCREENSHOT_TIMEOUT_PADDING_MS = 1500
const AI_BROWSER_RENDERER_SCREENSHOT_TIMEOUT_MAX_MS = 45000

const AI_BROWSER_RENDERER_OVERVIEW_TIMEOUT_DEFAULT_MS = 30000
const AI_BROWSER_RENDERER_OVERVIEW_TIMEOUT_MAX_MS = 65000

function toPositiveIntegerOrNull(value: unknown): number | null {
  const numeric = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : Number.NaN
  if (!Number.isFinite(numeric) || numeric <= 0) return null
  return Math.round(numeric)
}

function firstPositiveInteger(...values: unknown[]): number | null {
  for (const value of values) {
    const resolved = toPositiveIntegerOrNull(value)
    if (resolved !== null) return resolved
  }
  return null
}

function resolveRendererScreenshotCommandTimeoutMs(params: Record<string, unknown>): number {
  const explicitRendererTimeoutMs = firstPositiveInteger(
    params.rendererCommandTimeoutMs,
    params.renderer_command_timeout_ms,
  )
  if (explicitRendererTimeoutMs !== null) {
    return Math.min(explicitRendererTimeoutMs, AI_BROWSER_RENDERER_SCREENSHOT_TIMEOUT_MAX_MS)
  }

  const requestedCaptureTimeoutMs = firstPositiveInteger(
    params.totalTimeoutMs,
    params.total_timeout_ms,
    params.timeout_ms,
    params.timeoutMs,
  )
  if (requestedCaptureTimeoutMs === null) {
    return AI_BROWSER_RENDERER_SCREENSHOT_TIMEOUT_DEFAULT_MS
  }

  return Math.min(
    requestedCaptureTimeoutMs + AI_BROWSER_RENDERER_SCREENSHOT_TIMEOUT_PADDING_MS,
    AI_BROWSER_RENDERER_SCREENSHOT_TIMEOUT_MAX_MS,
  )
}


function resolveRendererOverviewCommandTimeoutMs(params: Record<string, unknown>): number {
  const explicitRendererTimeoutMs = firstPositiveInteger(
    params.rendererCommandTimeoutMs,
    params.renderer_command_timeout_ms,
  )
  if (explicitRendererTimeoutMs !== null) {
    return Math.min(explicitRendererTimeoutMs, AI_BROWSER_RENDERER_OVERVIEW_TIMEOUT_MAX_MS)
  }

  const requestedCaptureTimeoutMs = firstPositiveInteger(
    params.totalTimeoutMs,
    params.total_timeout_ms,
    params.timeout_ms,
    params.timeoutMs,
  )
  if (requestedCaptureTimeoutMs === null) {
    return AI_BROWSER_RENDERER_OVERVIEW_TIMEOUT_DEFAULT_MS
  }
  return Math.min(
    requestedCaptureTimeoutMs + AI_BROWSER_RENDERER_SCREENSHOT_TIMEOUT_PADDING_MS,
    AI_BROWSER_RENDERER_OVERVIEW_TIMEOUT_MAX_MS,
  )
}

async function runBrowserCommandWithRendererTimeout<T>(
  run: () => Promise<T>,
  timeoutMs: number,
): Promise<{ timedOut: false; value: T } | { timedOut: true }> {
  let timeoutId: ReturnType<typeof setTimeout> | null = null
  try {
    return await Promise.race([
      Promise.resolve().then(run).then((value) => ({ timedOut: false as const, value })),
      new Promise<{ timedOut: true }>((resolve) => {
        timeoutId = setTimeout(() => resolve({ timedOut: true as const }), timeoutMs)
      }),
    ])
  } finally {
    if (timeoutId !== null) {
      clearTimeout(timeoutId)
    }
  }
}

function buildRendererScreenshotTimeoutResponse(
  command: BrowserCommand,
  params: Record<string, unknown>,
  timeoutMs: number,
): Record<string, unknown> {
  const error = `Browser screenshot renderer IPC timed out after ${timeoutMs}ms`
  return {
    success: false,
    error,
    error_code: 'browser_screenshot_renderer_ipc_timeout',
    diagnostics: {
      viewport_id: command.viewport_id,
      command_id: command.command_id,
      command_type: command.command_type,
      error,
      captureTrace: [
        {
          stage: 'renderer_screenshot_ipc_timeout',
          timeout_ms: timeoutMs,
          skipped: true,
          command_id: command.command_id,
          command_type: command.command_type,
          requested_total_timeout_ms: firstPositiveInteger(
            params.totalTimeoutMs,
            params.total_timeout_ms,
            params.timeout_ms,
            params.timeoutMs,
          ),
        },
      ],
    },
  }
}


function buildRendererOverviewTimeoutResponse(
  command: BrowserCommand,
  params: Record<string, unknown>,
  timeoutMs: number,
): Record<string, unknown> {
  const error = `Browser page overview renderer IPC timed out after ${timeoutMs}ms`
  return {
    success: false,
    error,
    error_code: 'browser_overview_renderer_ipc_timeout',
    diagnostics: {
      viewport_id: command.viewport_id,
      command_id: command.command_id,
      command_type: command.command_type,
      error,
      captureTrace: [
        {
          stage: 'renderer_overview_ipc_timeout',
          timeout_ms: timeoutMs,
          skipped: true,
          command_id: command.command_id,
          command_type: command.command_type,
          requested_total_timeout_ms: firstPositiveInteger(
            params.totalTimeoutMs,
            params.total_timeout_ms,
            params.timeout_ms,
            params.timeoutMs,
          ),
        },
      ],
    },
  }
}


const browserControlPresenceSnapshots = new Map<string, BrowserControlPresenceSnapshot>()
const browserControlPresenceListeners = new Map<string, Set<() => void>>()

function getBrowserControlPresenceSnapshot(scopeKey: string): BrowserControlPresenceSnapshot {
  return browserControlPresenceSnapshots.get(scopeKey) ?? EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT
}

function notifyBrowserControlPresenceSubscribers(scopeKey: string): void {
  const listeners = browserControlPresenceListeners.get(scopeKey)
  if (!listeners) return
  listeners.forEach((listener) => listener())
}

function subscribeBrowserControlPresenceSnapshot(scopeKey: string, listener: () => void): () => void {
  let listeners = browserControlPresenceListeners.get(scopeKey)
  if (!listeners) {
    listeners = new Set()
    browserControlPresenceListeners.set(scopeKey, listeners)
  }
  listeners.add(listener)
  return () => {
    listeners?.delete(listener)
    if (listeners?.size === 0) {
      browserControlPresenceListeners.delete(scopeKey)
      browserControlPresenceSnapshots.delete(scopeKey)
    }
  }
}

function commitBrowserControlPresenceSnapshot(
  scopeKey: string,
  updater: (current: BrowserControlPresenceSnapshot) => BrowserControlPresenceSnapshot,
): void {
  const current = getBrowserControlPresenceSnapshot(scopeKey)
  const next = updater(current)
  if (Object.is(next, current)) return
  browserControlPresenceSnapshots.set(scopeKey, next)
  notifyBrowserControlPresenceSubscribers(scopeKey)
}

function resetBrowserControlPresenceSnapshot(scopeKey: string): void {
  if (getBrowserControlPresenceSnapshot(scopeKey) === EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT) return
  browserControlPresenceSnapshots.set(scopeKey, EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT)
  notifyBrowserControlPresenceSubscribers(scopeKey)
}

function publishBrowserControlPresenceEvent(scopeKey: string, event: BrowserControlPresenceEvent): void {
  commitBrowserControlPresenceSnapshot(scopeKey, (current) => reduceBrowserControlPresenceSnapshot(current, event))
}

interface BrowserControlOverlayRuntimeProps {
  scopeKey: string
  controlSessionId: string | null
  ownerProfileId?: string | null
  boundAiId?: string | null
  aiInstances: AIIdentityLike[]
  isActive: boolean
}

function BrowserControlOverlayRuntime({
  scopeKey,
  controlSessionId,
  ownerProfileId,
  boundAiId,
  aiInstances,
  isActive,
}: BrowserControlOverlayRuntimeProps) {
  const subscribeSnapshot = useCallback(
    (listener: () => void) => subscribeBrowserControlPresenceSnapshot(scopeKey, listener),
    [scopeKey],
  )
  const readSnapshot = useCallback(
    () => getBrowserControlPresenceSnapshot(scopeKey),
    [scopeKey],
  )
  const snapshot = useSyncExternalStore(
    subscribeSnapshot,
    readSnapshot,
    () => EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT,
  )

  useEffect(() => {
    resetBrowserControlPresenceSnapshot(scopeKey)
  }, [scopeKey])

  useEffect(() => {
    // Ungated by isActive: the presence store must be fed for every mounted browser viewport
    // (including background tabs) so the viewport tab can show which AI controls it. The cursor
    // overlay itself still renders only when active (BrowserControlOverlay gates on isActive).
    if (!controlSessionId) return
    const abortController = new AbortController()
    let cancelled = false

    void apiClient.subscribeViewportStream(
      controlSessionId,
      (sseEvent) => {
        if (cancelled || sseEvent.event !== 'viewport_state_update') return
        const eventData = sseEvent.data && typeof sseEvent.data === 'object' && !Array.isArray(sseEvent.data)
          ? sseEvent.data as Record<string, unknown>
          : null
        const innerState = eventData?.state
        const browserControlEvent = parseBrowserControlPresenceEvent(innerState)
        if (!browserControlEvent) return
        publishBrowserControlPresenceEvent(scopeKey, browserControlEvent)
      },
      abortController.signal,
      ownerProfileId || undefined,
      boundAiId || undefined,
    ).catch((error) => {
      if (!cancelled && (error as Error)?.name !== 'AbortError') {
        console.debug('[ChromiumBrowser] Browser control presence stream ended:', error)
      }
    })

    return () => {
      cancelled = true
      abortController.abort()
    }
  }, [boundAiId, controlSessionId, ownerProfileId, scopeKey])

  return (
    <BrowserControlOverlay
      snapshot={snapshot}
      aiInstances={aiInstances}
      isActive={isActive}
    />
  )
}

// =============================================================================
// ChromiumBrowserRenderer Component
// =============================================================================

function ChromiumBrowserRenderer({
  instance,
  isActive = true,
  initialUrl = DEFAULT_BROWSER_LANDING_URL,
  profileName = 'default',
  canvasNodeId,
  canvasBindMode,
  canvasTargetAiId,
  canvasTargetAiName: _canvasTargetAiName,
  presentation,
}: ChromiumBrowserRendererProps) {
  const { t } = useTranslation()
  const updateViewportState = useStore(
    (state) => state.updateViewportState as (instanceId: string, state: Record<string, unknown>) => void
  )
  const updateViewportSession = useStore(
    (state) => state.updateViewportSession as (instanceId: string, sessionId: string | null) => void
  )
  const authUser = useStore((state) => (state as any).auth?.user)
  const currentAI = useStore((state) => ((state as any).currentAI || null) as AIIdentityLike | null)
  const aiInstances = useStore((state) => (((state as any).aiInstances || []) as AIIdentityLike[]))
  const webviewRef = useRef<any>(null)
  const webviewHostRef = useRef<HTMLDivElement | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const viewportStateSyncTimerRef = useRef<number | null>(null)
  const pendingViewportStateSyncRef = useRef<(() => void) | null>(null)
  const bootstrappedRef = useRef(false)
  const disposedRef = useRef(false)
  const activeSessionRef = useRef<string | null>(null)

  const sessionAuthorityByIdRef = useRef<Map<string, ViewportSessionAuthoritySnapshot>>(new Map())
  const bindingSignatureRef = useRef<string | null>(null)
  const skipRestoreRef = useRef(false)
  const localBinding = useViewportLocalBinding()
  const effectiveCanvasNodeId = canvasNodeId || localBinding.canvasNodeId
  const effectiveCanvasBindMode = normalizeCanvasBindMode(canvasBindMode ?? localBinding.bindMode)
  const effectiveCanvasTargetAiId = String(canvasTargetAiId || localBinding.aiId || '').trim()
  const resolvedUserId = resolveAuthUserProfileId(authUser)
  const fallbackOwnerProfileId = useMemo(() => resolveAuthUserProfileId(authUser), [authUser])
  const currentAiId = normalizeAIIdentityId(currentAI?.ai_instance_id)
  const spatialMode = effectiveCanvasNodeId ? 'canvas' : 'dock'
  const initialNavigationUrl = toKaitBrowserNavigationUrl(initialUrl)
  const initialDisplayUrl = toKaitBrowserDisplayUrl(initialNavigationUrl)
  const initialDisplayTitle = toKaitBrowserDisplayTitle('', initialNavigationUrl)
  const [partition, setPartition] = useState<string | null>(null)
  // Display-only identity of the signed-in KAIT account. The partition key stays the
  // storage boundary, so showing the account name here never changes where data lives.
  const [accountProfile, setAccountProfile] = useState<{
    displayName: string | null
    avatarUrl: string | null
  } | null>(null)
  const [guestContentsId, setGuestContentsId] = useState<number | null>(null)
  const [urlInput, setUrlInput] = useState(initialDisplayUrl)
  const [webviewSrc, setWebviewSrc] = useState('')
  const [incognito, setIncognito] = useState(false)
  const [showProfileMenu, setShowProfileMenu] = useState(false)
  const [showBrowserSettings, setShowBrowserSettings] = useState(false)
  // The full settings page is a separate surface from the quick modal. It is held in
  // state rather than driven by the address bar because the webview substrate for an
  // internal page is about:blank, which the URL sync would re-read as the start page.
  const [showBrowserSettingsPage, setShowBrowserSettingsPage] = useState(false)
  const [showTranslationMenu, setShowTranslationMenu] = useState(false)
  const [showContentBlockingMenu, setShowContentBlockingMenu] = useState(false)
  const [showSecureNetworkMenu, setShowSecureNetworkMenu] = useState(false)
  const [showExtensionsMenu, setShowExtensionsMenu] = useState(false)
  // Installed store extensions drive both the manager list and the pinned toolbar icons.
  const storeExtensions = useStoreExtensions(profileName, incognito)
  const reloadStoreExtensions = storeExtensions.reload
  // Installing happens on the store page, outside this component, so the list is re-read
  // whenever the manager opens. Without this the panel kept whatever was on disk at mount
  // time and only moved after some unrelated action forced a reload.
  useEffect(() => {
    if (!showExtensionsMenu) return
    void reloadStoreExtensions()
  }, [showExtensionsMenu, reloadStoreExtensions])
  const [showScreenshotMenu, setShowScreenshotMenu] = useState(false)
  const [captureFeedback, setCaptureFeedback] = useState<string | null>(null)
  const [regionCapture, setRegionCapture] = useState<BrowserRegionCaptureState | null>(null)
  const [translationState, setTranslationState] = useState<BrowserTranslationState | null>(null)
  const [contentBlockingState, setContentBlockingState] = useState<BrowserContentBlockingState | null>(null)
  const [aiRegistered, setAiRegistered] = useState(false)
  // wsConnected / aiActivityLabel are maintained by the WS control loop for a future
  // surface but are not read here — the tab's control indicator is driven by the
  // backend-authoritative control subscription (see browserControlProjection.ts).
  const [_wsConnected, setWsConnected] = useState(false)
  const [_aiActivityLabel, setAiActivityLabel] = useState<string | null>(null)
  const bindingRequestSeqRef = useRef(0)
  const translationStateRequestSeqRef = useRef(0)
  const contentBlockingStateRequestSeqRef = useRef(0)
  const autoTranslatePageKeyRef = useRef<string | null>(null)
  const lastRequestedInitialUrlScopeRef = useRef<string | null>(null)
  const aiBrowserStateSyncSeqRef = useRef(0)
  const lastObservedRuntimeUrlRef = useRef<string | null>(null)
  const faviconUrlRef = useRef('')
  const lastLocallyReadyUrlRef = useRef<string | null>(null)
  const aiActivityResetTimerRef = useRef<number | null>(null)
  const captureFeedbackResetTimerRef = useRef<number | null>(null)
  const pendingNavigationTargetRef = useRef<string | null>(null)
  const pendingNavigationTimerRef = useRef<number | null>(null)
  const [bindingRequest, setBindingRequest] = useState<{
    id: number
    detail: BrowserBindingRequestDetail
  } | null>(null)
  const [browserState, setBrowserState] = useState<BrowserUIState>({
    url: initialDisplayUrl,
    title: initialDisplayTitle,
    canGoBack: false,
    canGoForward: false,
    isLoading: true,
    isSecure: false,
    faviconUrl: '',
  })

  useEffect(() => {
    faviconUrlRef.current = browserState.faviconUrl
  }, [browserState.faviconUrl])

  const clearLocalReadySignal = useCallback(() => {
    lastLocallyReadyUrlRef.current = null
  }, [])

  const clearAIActivityResetTimer = useCallback(() => {
    if (aiActivityResetTimerRef.current !== null) {
      window.clearTimeout(aiActivityResetTimerRef.current)
      aiActivityResetTimerRef.current = null
    }
  }, [])

  const scheduleAIActivityReset = useCallback((delayMs = 1200) => {
    clearAIActivityResetTimer()
    aiActivityResetTimerRef.current = window.setTimeout(() => {
      aiActivityResetTimerRef.current = null
      setAiActivityLabel(null)
    }, delayMs)
  }, [clearAIActivityResetTimer])

  const clearCaptureFeedbackResetTimer = useCallback(() => {
    if (captureFeedbackResetTimerRef.current !== null) {
      window.clearTimeout(captureFeedbackResetTimerRef.current)
      captureFeedbackResetTimerRef.current = null
    }
  }, [])

  const showCaptureFeedback = useCallback((label: string | null, delayMs = 1800) => {
    clearCaptureFeedbackResetTimer()
    setCaptureFeedback(label)
    if (label && delayMs > 0) {
      captureFeedbackResetTimerRef.current = window.setTimeout(() => {
        captureFeedbackResetTimerRef.current = null
        setCaptureFeedback(null)
      }, delayMs)
    }
  }, [clearCaptureFeedbackResetTimer])

  const rememberLocalReadyUrl = useCallback((value: string | null | undefined) => {
    const normalizedValue = String(value || '').trim()
    lastLocallyReadyUrlRef.current = normalizedValue || null
  }, [])

  const readWebviewString = useCallback((targetWebview: any, methodName: 'getURL' | 'getTitle') => {
    const webview = targetWebview ?? webviewRef.current
    const reader = webview?.[methodName]
    if (typeof reader !== 'function') return ''

    try {
      const value = reader.call(webview)
      return typeof value === 'string' ? value : ''
    } catch {
      return ''
    }
  }, [])

  const readWebviewBoolean = useCallback((targetWebview: any, methodName: 'canGoBack' | 'canGoForward') => {
    const webview = targetWebview ?? webviewRef.current
    const reader = webview?.[methodName]
    if (typeof reader !== 'function') return null

    try {
      return reader.call(webview) === true
    } catch {
      return null
    }
  }, [])

  const toVisibleBrowserStateUrl = useCallback((value: unknown) => toKaitBrowserDisplayUrl(value), [])

  const toVisibleBrowserStateTitle = useCallback((title: unknown, pageUrl: unknown) => toKaitBrowserDisplayTitle(title, pageUrl), [])

  const readWebviewLoadingState = useCallback((targetWebview?: any): boolean | null => {
    const webview = targetWebview ?? webviewRef.current
    for (const methodName of ['isLoadingMainFrame', 'isLoading']) {
      const reader = webview?.[methodName]
      if (typeof reader !== 'function') continue
      try {
        const value = reader.call(webview)
        if (typeof value === 'boolean') {
          return value
        }
      } catch {
        // Ignore transient webview readiness errors.
      }
    }
    return null
  }, [])

  const instanceId = instance?.id || null
  const instanceSessionId = instance?.sessionId || null
  const instanceState = (instance?.state && typeof instance.state === 'object')
    ? (instance.state as Record<string, unknown>)
    : null
  const configuredViewportId = typeof instanceState?.viewport_id === 'string'
    ? instanceState.viewport_id.trim()
    : ''
  const initialViewportId = resolveBrowserViewportIdCandidate(
    configuredViewportId,
    instanceId,
  )
  const [sessionId, setSessionId] = useState<string | null>(instanceSessionId)
  const [viewportId, setViewportId] = useState<string | null>(initialViewportId)
  const [controlTransportIdentity, setControlTransportIdentity] = useState<BrowserSessionIdentity | null>(null)
  const controlSessionId = sessionId || instanceSessionId || null
  const bridgeViewportId = viewportId || initialViewportId || null
  const bindingViewportId = bridgeViewportId || controlSessionId || instanceId || null
  const controlPresenceScopeKey = bindingViewportId || 'browser'
  const stateAuthorityProfile = normalizeViewportStateText(instanceState, 'authority_profile')
  const stateAuthorityOwnerKind = normalizeViewportStateText(instanceState, 'authority_owner_kind')
  const stateSemanticOwnerId = normalizeViewportStateText(instanceState, 'semantic_owner_id')
  const stateOperatorAiId = normalizeViewportStateText(instanceState, 'operator_ai_id')
  const stateOwnerProfileId = normalizeViewportStateText(instanceState, 'owner_profile_id')
  const stateBoundAiId = normalizeViewportStateText(instanceState, 'bound_ai_id')
  const stateHandoffPolicy = normalizeViewportStateText(instanceState, 'handoff_policy')
  const stateInterruptPolicy = normalizeViewportStateText(instanceState, 'interrupt_policy')
  const authorityInput = useMemo(() => ({
    spatialMode,
    authorityProfile: stateAuthorityProfile,
    authorityOwnerKind: stateAuthorityOwnerKind,
    semanticOwnerId: stateSemanticOwnerId,
    operatorAiId: stateOperatorAiId,
    handoffPolicy: stateHandoffPolicy,
    interruptPolicy: stateInterruptPolicy,
    ownerProfileId: stateOwnerProfileId,
    boundAiId: stateBoundAiId,
    canvasNodeId: effectiveCanvasNodeId,
    canvasBindMode: effectiveCanvasBindMode,
    canvasTargetAiId: effectiveCanvasTargetAiId,
    currentUserId: stateOwnerProfileId ? undefined : resolvedUserId,
    currentAiId,
    fallbackOwnerProfileId: stateOwnerProfileId ? undefined : fallbackOwnerProfileId,
  }), [
    currentAiId,
    effectiveCanvasBindMode,
    effectiveCanvasNodeId,
    effectiveCanvasTargetAiId,
    fallbackOwnerProfileId,
    resolvedUserId,
    spatialMode,
    stateAuthorityOwnerKind,
    stateAuthorityProfile,
    stateBoundAiId,
    stateHandoffPolicy,
    stateInterruptPolicy,
    stateOperatorAiId,
    stateOwnerProfileId,
    stateSemanticOwnerId,
  ])
  const authority = useMemo(() => deriveViewportAuthorityContract(authorityInput), [authorityInput])
  const ownerProfileId = authority.ownerProfileId
  const boundAiId = authority.boundAiId
  const bindingSignature = useMemo(() => buildViewportSessionAuthoritySignature(authorityInput), [authorityInput])
  const activeControlTransportIdentity = useMemo(() => {
    if (!controlTransportIdentity?.sessionId || !controlSessionId || !bridgeViewportId) return null
    if (controlTransportIdentity.sessionId !== controlSessionId) return null
    if (controlTransportIdentity.viewportId && controlTransportIdentity.viewportId !== bridgeViewportId) return null
    return controlTransportIdentity
  }, [bridgeViewportId, controlSessionId, controlTransportIdentity])
  const translationGuestPreloadPath =
    getElectronAPI()?.browser?.translation?.guestPreloadPath || ''

  const operatorAiId = useMemo(() => normalizeAIIdentityId(stateOperatorAiId), [stateOperatorAiId])

  // Project the backend-authoritative control subscription (open/closed) into
  // instance.state so the browser tab can wrap itself with the controlling AI's
  // identity. The presence store is fed by the ungated SSE stream (per viewport);
  // this renderer owns the scope key, so it is the single writer of browser_control.
  const controlPresenceSnapshot = useSyncExternalStore(
    useCallback(
      (listener: () => void) => subscribeBrowserControlPresenceSnapshot(controlPresenceScopeKey, listener),
      [controlPresenceScopeKey],
    ),
    useCallback(() => getBrowserControlPresenceSnapshot(controlPresenceScopeKey), [controlPresenceScopeKey]),
    () => EMPTY_BROWSER_CONTROL_PRESENCE_SNAPSHOT,
  )
  const browserControlProjection = useMemo(
    () => deriveBrowserControlFromSubscription(controlPresenceSnapshot.subscription),
    [controlPresenceSnapshot.subscription],
  )
  const lastBrowserControlJsonRef = useRef<string>('')
  useEffect(() => {
    if (!instanceId) return
    const json = JSON.stringify(browserControlProjection)
    if (json === lastBrowserControlJsonRef.current) return
    lastBrowserControlJsonRef.current = json
    updateViewportState(instanceId, { [BROWSER_CONTROL_STATE_KEY]: browserControlProjection })
  }, [instanceId, browserControlProjection, updateViewportState])

  const matchedOperatorAi = useMemo(() => {
    if (!operatorAiId) return null
    const currentId = normalizeAIIdentityId(currentAI?.ai_instance_id || currentAI?.id)
    if (currentId === operatorAiId && currentAI) {
      return currentAI
    }
    return aiInstances.find((candidate) => (
      normalizeAIIdentityId(candidate?.ai_instance_id || candidate?.id) === operatorAiId
    )) || null
  }, [aiInstances, currentAI, operatorAiId])

  const operatorAiName = useMemo(() => {
    const matchedName = typeof matchedOperatorAi?.name === 'string' ? matchedOperatorAi.name.trim() : ''
    if (matchedName) return matchedName
    return operatorAiId ? 'AI operator' : 'Unknown operator'
  }, [matchedOperatorAi?.name, operatorAiId])

  const applyLocalCommandPointer = useCallback((command: BrowserCommand) => {
    const pointerEvent = buildLocalBrowserPointerEvent({
      command,
      browserSessionId: controlSessionId,
      viewportId: bridgeViewportId,
      operatorAiId: normalizeAIIdentityId(command.operator_ai_id) || operatorAiId || null,
      operatorLabel: normalizeAIIdentityId(command.operator_label) || (operatorAiId ? operatorAiName : null),
    })
    if (!pointerEvent) return
    publishBrowserControlPresenceEvent(controlPresenceScopeKey, pointerEvent)
  }, [bridgeViewportId, controlPresenceScopeKey, controlSessionId, operatorAiId, operatorAiName])

  useEffect(() => () => {
    clearAIActivityResetTimer()
  }, [clearAIActivityResetTimer])

  useEffect(() => () => {
    clearCaptureFeedbackResetTimer()
  }, [clearCaptureFeedbackResetTimer])

  useEffect(() => {
    if (!regionCapture) return undefined
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      setRegionCapture(null)
      showCaptureFeedback('Region capture cancelled')
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [regionCapture, showCaptureFeedback])

  useEffect(() => {
    activeSessionRef.current = controlSessionId
  }, [controlSessionId])

  useEffect(() => {
    if (instanceSessionId && instanceSessionId !== sessionId) {
      setSessionId(instanceSessionId)
    }
  }, [instanceSessionId, sessionId])

  useEffect(() => {
    if (initialViewportId && initialViewportId !== viewportId) {
      setViewportId(initialViewportId)
    }
  }, [initialViewportId, viewportId])

  const isViewportInstanceStillOpen = useCallback((): boolean => (
    Boolean(
      instanceId &&
      useStore.getState().viewportInstances.some((viewport) => viewport.id === instanceId)
    )
  ), [instanceId])

  const closeViewportSessionSafely = useCallback(async (
    targetSessionId: string | null | undefined,
    authoritySnapshot?: ViewportSessionAuthoritySnapshot | null,
  ): Promise<void> => {
    const normalizedSessionId = String(targetSessionId || '').trim()
    if (!normalizedSessionId) return
    const snapshot = authoritySnapshot
      || sessionAuthorityByIdRef.current.get(normalizedSessionId)
      || createViewportSessionAuthoritySnapshot()
    try {
      await apiClient.closeViewport(normalizedSessionId, snapshot.ownerProfileId, snapshot.boundAiId)
      sessionAuthorityByIdRef.current.delete(normalizedSessionId)
    } catch (err) {
      console.warn('[ChromiumBrowser] Failed to close stale viewport session:', err)
    }
  }, [])

  const syncSessionToStore = useCallback((nextIdentity: BrowserSessionIdentity | null) => {
    if (disposedRef.current) return
    const nextSessionId = nextIdentity?.sessionId ?? null
    const nextViewportId = nextIdentity?.viewportId ?? viewportId ?? initialViewportId ?? null
    if (nextSessionId && nextIdentity) {
      sessionAuthorityByIdRef.current.set(nextSessionId, {
        ownerProfileId: nextIdentity.ownerProfileId,
        boundAiId: nextIdentity.boundAiId,
      })
    }
    setControlTransportIdentity(nextIdentity)
    setSessionId(nextSessionId)
    if (nextViewportId) {
      setViewportId(nextViewportId)
    }
    if (instanceId) {
      updateViewportSession(instanceId, nextSessionId)
      updateViewportState(instanceId, {
        ...buildViewportAuthorityState({
          spatialMode,
          semanticOwnerId: authority.semanticOwnerId,
          authorityProfile: authority.authorityProfile,
          authorityOwnerKind: authority.authorityOwnerKind,
          ownerProfileId: authority.ownerProfileId,
          boundAiId: authority.boundAiId,
        }),
        session_id: nextSessionId,
        viewport_id: nextViewportId,
        session_slot_type: 'chromium_browser',
        runtime_owner: 'chromium_browser',
      })
    }
  }, [authority.authorityOwnerKind, authority.authorityProfile, authority.boundAiId, authority.ownerProfileId, authority.semanticOwnerId, initialViewportId, instanceId, spatialMode, updateViewportSession, updateViewportState, viewportId])

  const restoreSession = useCallback(async (targetSessionId: string): Promise<BrowserSessionRestoreResult> => {
    const requestedAuthority = createViewportSessionAuthoritySnapshot(ownerProfileId, boundAiId)
    try {
      const info = await apiClient.getSessionInfo(
        targetSessionId,
        requestedAuthority.ownerProfileId,
        requestedAuthority.boundAiId,
      )
      const resolvedAuthority = resolveViewportSessionAuthoritySnapshot(info, requestedAuthority)
      return {
        status: 'restored',
        identity: {
          sessionId: normalizeBrowserIdentityText(info.session_id) || targetSessionId,
          viewportId: resolveBrowserViewportIdFromSessionInfo(info, bridgeViewportId),
          ...resolvedAuthority,
        },
      }
    } catch (err) {
      const canRetryExactSameUser = Boolean(
        isViewportSessionNotFoundError(err) &&
        resolvedUserId &&
        bridgeViewportId &&
        (requestedAuthority.ownerProfileId || requestedAuthority.boundAiId)
      )
      if (!canRetryExactSameUser) {
        if (isViewportSessionNotFoundError(err)) {
          return { status: 'not_found' }
        }
        console.warn('[ChromiumBrowser] Failed to restore backend session:', targetSessionId, err)
        return { status: 'blocked' }
      }

      try {
        const exactInfo = await apiClient.getSessionInfo(targetSessionId, null, null)
        const identity = resolveExactSameUserChromiumSessionIdentity(
          exactInfo,
          targetSessionId,
          bridgeViewportId!,
          resolvedUserId!,
        )
        if (!identity) {
          console.warn('[ChromiumBrowser] Rejected unsafe exact-session recovery candidate:', targetSessionId)
          return { status: 'blocked' }
        }
        return { status: 'restored', identity }
      } catch (fallbackError) {
        if (isViewportSessionNotFoundError(fallbackError)) {
          return { status: 'not_found' }
        }
        console.warn('[ChromiumBrowser] Exact-session recovery lookup failed:', targetSessionId, fallbackError)
        return { status: 'blocked' }
      }
    }
  }, [boundAiId, bridgeViewportId, ownerProfileId, resolvedUserId])

  const createSession = useCallback(async (): Promise<BrowserSessionIdentity | null> => {
    const requestedViewportId = bridgeViewportId || instanceId
    const requestedSessionId = instanceSessionId || sessionId || instanceId
    if (!requestedViewportId || !requestedSessionId) {
      return null
    }
    const requestedAuthority = createViewportSessionAuthoritySnapshot(ownerProfileId, boundAiId)

    try {
      const created = await apiClient.createViewport(
        'chromium_browser',
        withCanvasViewportBindingConfig(
          {
            viewport_id: requestedViewportId,
            profile_name: profileName,
            initial_url: initialNavigationUrl,
            spatial_mode: authority.spatialMode,
            authority_profile: authority.authorityProfile,
            authority_owner_kind: authority.authorityOwnerKind,
            semantic_owner_id: authority.semanticOwnerId,
            operator_ai_id: authority.operatorAiId,
            handoff_policy: authority.handoffPolicy,
            interrupt_policy: authority.interruptPolicy,
            owner_profile_id: requestedAuthority.ownerProfileId,
            bound_ai_id: requestedAuthority.boundAiId,
          },
          {
            canvasNodeId: effectiveCanvasNodeId,
            canvasBindMode: effectiveCanvasBindMode,
            canvasTargetAiId: effectiveCanvasTargetAiId,
            currentUserId: resolvedUserId,
            currentAiId,
            fallbackOwnerProfileId,
            spatialMode,
          }
        ),
        { sessionId: requestedSessionId }
      )
      const resolvedAuthority = resolveViewportSessionAuthoritySnapshot(created, requestedAuthority)
      return {
        sessionId: normalizeBrowserIdentityText(created.session_id) || requestedSessionId,
        viewportId: resolveBrowserViewportIdFromSessionInfo(created, requestedViewportId),
        ...resolvedAuthority,
      }
    } catch (err) {
      console.error('[ChromiumBrowser] Failed to create backend session:', err)
      return null
    }
  }, [
    authority.authorityOwnerKind,
    authority.authorityProfile,
    authority.handoffPolicy,
    authority.interruptPolicy,
    authority.operatorAiId,
    authority.semanticOwnerId,
    authority.spatialMode,
    boundAiId,
    bridgeViewportId,
    currentAiId,
    effectiveCanvasBindMode,
    effectiveCanvasNodeId,
    effectiveCanvasTargetAiId,
    fallbackOwnerProfileId,
    initialNavigationUrl,
    instanceId,
    instanceSessionId,
    ownerProfileId,
    profileName,
    resolvedUserId,
    sessionId,
    spatialMode,
  ])

  const bootstrapSession = useCallback(async (): Promise<void> => {
    if (bootstrappedRef.current) return
    bootstrappedRef.current = true

    const preferredSessionId = sessionId || instanceSessionId || instanceId
    const bootstrapKey = buildBrowserSessionBootstrapKey({
      preferredSessionId,
      instanceId,
      ownerProfileId: ownerProfileId ?? null,
      bindingSignature,
    })

    const resolvedIdentity = await runSharedBrowserSessionBootstrap(
      bootstrapKey,
      async () => {
        if (!skipRestoreRef.current && preferredSessionId) {
          const restored = await restoreSession(preferredSessionId)
          if (restored.status === 'restored') {
            return restored.identity
          }
          if (restored.status === 'blocked') {
            return null
          }
        }

        return createSession()
      }
    )

    if (resolvedIdentity?.sessionId) {
      if (!disposedRef.current && isViewportInstanceStillOpen()) {
        syncSessionToStore(resolvedIdentity)
      } else if (!isViewportInstanceStillOpen()) {
        await closeViewportSessionSafely(resolvedIdentity.sessionId, resolvedIdentity)
      }
    }
    skipRestoreRef.current = false
  }, [
    bindingSignature,
    closeViewportSessionSafely,
    createSession,
    instanceId,
    instanceSessionId,
    isViewportInstanceStillOpen,
    ownerProfileId,
    restoreSession,
    sessionId,
    syncSessionToStore,
  ])

  useEffect(() => {
    void bootstrapSession()
  }, [bootstrapSession])

  // React Refresh can preserve bootstrappedRef across a renderer hot update while
  // newly added transport-scope state starts empty. Rejoin the same bootstrap
  // promise and restore only the existing exact session; never create from here.
  useEffect(() => {
    if (activeControlTransportIdentity || !bootstrappedRef.current) return
    const preferredSessionId = controlSessionId || instanceId
    if (!preferredSessionId || !bridgeViewportId) return

    let cancelled = false
    const bootstrapKey = buildBrowserSessionBootstrapKey({
      preferredSessionId,
      instanceId,
      ownerProfileId: ownerProfileId ?? null,
      bindingSignature,
    })
    void runSharedBrowserSessionBootstrap(bootstrapKey, async () => {
      const restored = await restoreSession(preferredSessionId)
      return restored.status === 'restored' ? restored.identity : null
    }).then((identity) => {
      if (
        cancelled ||
        !identity?.sessionId ||
        disposedRef.current ||
        !isViewportInstanceStillOpen()
      ) return
      syncSessionToStore(identity)
    })

    return () => {
      cancelled = true
    }
  }, [
    activeControlTransportIdentity,
    bindingSignature,
    bridgeViewportId,
    controlSessionId,
    instanceId,
    isViewportInstanceStillOpen,
    ownerProfileId,
    restoreSession,
    syncSessionToStore,
  ])

  useEffect(() => {
    disposedRef.current = false
    return () => {
      disposedRef.current = true
      const sid = activeSessionRef.current
      if (sid && !isViewportInstanceStillOpen()) {
        void closeViewportSessionSafely(sid)
      }
    }
  }, [closeViewportSessionSafely, isViewportInstanceStillOpen])

  const syncGuestContentsId = useCallback((targetWebview?: any) => {
    const webview = targetWebview ?? webviewRef.current
    if (!webview || typeof webview.getWebContentsId !== 'function') return

    try {
      const nextGuestContentsId = Number(webview.getWebContentsId())
      if (!Number.isInteger(nextGuestContentsId) || nextGuestContentsId <= 0) return false
      setGuestContentsId((current) => (current === nextGuestContentsId ? current : nextGuestContentsId))
      return true
    } catch {
      // Ignore guest webContents lookup races until the webview is ready.
      return false
    }
  }, [])

  const retainedWebviewNodesRef = useRef<() => any[]>(() => [])
  const syncWebviewHostSize = useCallback((targetWebview?: any | null) => {
    const host = webviewHostRef.current
    if (!host) return false
    const rect = host.getBoundingClientRect()
    if (targetWebview) return syncAttachedWebviewElementSize(targetWebview, rect)
    // Hidden tabs keep rendering for AI control, so their captures and coordinates must
    // follow the same host box as the visible tab rather than a size from when they were shown.
    let changed = false
    for (const webview of new Set([webviewRef.current, ...retainedWebviewNodesRef.current()])) {
      if (webview && syncAttachedWebviewElementSize(webview, rect)) changed = true
    }
    return changed
  }, [])

  const bindWebviewRef = useCallback((nextWebview: any | null) => {
    webviewRef.current = nextWebview
    if (!nextWebview) {
      return
    }
    syncGuestContentsId(nextWebview)
    syncWebviewHostSize(nextWebview)
  }, [syncGuestContentsId, syncWebviewHostSize])

  const retainedTabs = useRetainedBrowserTabs(bridgeViewportId, partition, webviewSrc || 'about:blank', bindWebviewRef)
  const retainedTabsRef = useRef(retainedTabs)
  retainedTabsRef.current = retainedTabs
  retainedWebviewNodesRef.current = retainedTabs.nodes
  const hasTargetBridge = Boolean(getElectronAPI()?.aiBrowser?.targetCommand)
  const backgroundActivityTargetId = resolveBackgroundActivityTargetId(controlPresenceSnapshot)
  const backgroundActivitySlotId = backgroundActivityTargetId ? retainedTabs.slotIdForTarget(backgroundActivityTargetId) : null

  useEffect(() => {
    const focus = (event: Event) => {
      const detail = (event as CustomEvent<BrowserLoginFocus>).detail
      if (!detail || !bridgeViewportId || detail.viewport_id !== bridgeViewportId ||
        !controlSessionId || detail.browser_session_id !== `browser:${controlSessionId.replace(/^browser:/, '')}` ||
        typeof detail.accept !== 'function') return
      detail.accept(retainedTabsRef.current.runTabCommand('tab_select', {
        target_id: detail.target_id, target_generation: detail.target_generation,
      }).then(result => result?.success === true))
    }
    window.addEventListener(BROWSER_LOGIN_FOCUS_EVENT, focus)
    return () => window.removeEventListener(BROWSER_LOGIN_FOCUS_EVENT, focus)
  }, [bridgeViewportId, controlSessionId])
  // A page's new-window request (Control+click, target=_blank) opens as a tab of this session,
  // in the background when the browser asked for a background tab.
  useEffect(() => {
    const subscribe = getElectronAPI()?.aiBrowser?.onOpenTarget
    if (!hasTargetBridge || !bridgeViewportId || typeof subscribe !== 'function') return
    return subscribe((request) => {
      if (request?.viewport_id !== bridgeViewportId || typeof request.url !== 'string') return
      void retainedTabsRef.current.enqueue(() => retainedTabsRef.current.runTabCommand('tab_new', { url: request.url, foreground: request.foreground === true }))
    })
  }, [bridgeViewportId, hasTargetBridge])

  useEffect(() => {
    const host = webviewHostRef.current
    if (!host) return

    let rafId = 0
    let timeoutIds: number[] = []

    const scheduleSync = () => {
      cancelAnimationFrame(rafId)
      rafId = requestAnimationFrame(() => {
        rafId = 0
        syncWebviewHostSize()
      })
    }

    const settleAfterLayoutChange = () => {
      scheduleSync()
      timeoutIds.forEach((timeoutId) => window.clearTimeout(timeoutId))
      timeoutIds = [60, 180, 360].map((delay) => window.setTimeout(() => {
        syncWebviewHostSize()
      }, delay))
    }

    // Electron webview can retain stale pixel bounds after hidden-tab restore or
    // adjacent panel relayout, so we actively resync it to the visible host box.
    const observer = typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(() => {
        settleAfterLayoutChange()
      })
      : null

    observer?.observe(host)
    window.addEventListener('resize', settleAfterLayoutChange, { passive: true })
    settleAfterLayoutChange()

    return () => {
      cancelAnimationFrame(rafId)
      timeoutIds.forEach((timeoutId) => window.clearTimeout(timeoutId))
      observer?.disconnect()
      window.removeEventListener('resize', settleAfterLayoutChange)
    }
  }, [partition, syncWebviewHostSize, webviewSrc, retainedTabs.activeSlotId])

  useEffect(() => {
    if (bindingSignatureRef.current === null) {
      bindingSignatureRef.current = bindingSignature
      return
    }
    if (bindingSignatureRef.current === bindingSignature) return
    bindingSignatureRef.current = bindingSignature

    const existingSessionId = controlSessionId || instanceSessionId || instanceId || null
    const existingAuthority = existingSessionId
      ? sessionAuthorityByIdRef.current.get(existingSessionId)
      : null
    if (existingSessionId) {
      void closeViewportSessionSafely(existingSessionId, existingAuthority).catch(() => {
        // ignore close race during scope rebind
      })
    }
    syncSessionToStore(null)
    skipRestoreRef.current = true
    bootstrappedRef.current = false
  }, [
    bindingSignature,
    controlSessionId,
    closeViewportSessionSafely,
    instanceId,
    instanceSessionId,
    syncSessionToStore,
  ])

  const syncViewportNavigationState = useCallback((
    nextUrl: string,
    options?: {
      pageTitle?: string
      faviconUrl?: string | null
      extraState?: Record<string, unknown>
    }
  ) => {
    if (!instanceId || !nextUrl) return

    const currentInstance = useStore.getState().getViewportById(instanceId)
    const currentState = ((currentInstance?.state || {}) as Record<string, unknown>)
    const normalizedPageTitle = typeof options?.pageTitle === 'string'
      ? options.pageTitle.trim()
      : undefined
    const nextBoundAiId = effectiveCanvasBindMode === 'pinned'
      ? (effectiveCanvasTargetAiId || null)
      : null
    const nextCanvasNodeId = effectiveCanvasNodeId || null

    const nextState: Record<string, unknown> = {}
    if (currentState.url !== nextUrl) {
      nextState.url = nextUrl
    }
    if (currentState.last_opened_url !== nextUrl) {
      nextState.last_opened_url = nextUrl
    }
    if (currentState.url !== nextUrl || currentState.last_opened_url !== nextUrl) {
      nextState.last_opened_at = Date.now()
    }
    if (currentState.bind_mode !== effectiveCanvasBindMode) {
      nextState.bind_mode = effectiveCanvasBindMode
    }
    if (!Object.is(currentState.bound_ai_id ?? null, nextBoundAiId)) {
      nextState.bound_ai_id = nextBoundAiId
    }
    if (!Object.is(currentState.canvas_node_id ?? null, nextCanvasNodeId)) {
      nextState.canvas_node_id = nextCanvasNodeId
    }
    if (normalizedPageTitle !== undefined && currentState.page_title !== normalizedPageTitle) {
      nextState.page_title = normalizedPageTitle
    }
    if (Object.prototype.hasOwnProperty.call(options || {}, 'faviconUrl')) {
      const nextFaviconUrl = options?.faviconUrl || null
      if (!Object.is(currentState.browser_favicon_url ?? null, nextFaviconUrl)) {
        nextState.browser_favicon_url = nextFaviconUrl
      }
    }
    const currentChatCandidate = (currentState.chat_context_candidate && typeof currentState.chat_context_candidate === 'object')
      ? (currentState.chat_context_candidate as Record<string, unknown>)
      : null
    const currentChatCandidateState = (currentChatCandidate?.state && typeof currentChatCandidate.state === 'object')
      ? (currentChatCandidate.state as Record<string, unknown>)
      : null
    if (isKaitBrowserHomeUrl(nextUrl)) {
      // The blank/start page is not a real page. An empty browser must not keep
      // advertising the last-visited site as a live chat-context candidate, or
      // the composer's viewport-context subscription chip stays stuck on it.
      if (currentChatCandidate !== null) {
        nextState.chat_context_candidate = null
      }
    } else {
      const nextPageTitle = normalizedPageTitle || String(currentState.page_title || '')
      const shouldUpdateChatCandidate =
        currentChatCandidateState?.url !== nextUrl || currentChatCandidateState?.page_title !== nextPageTitle
      if (shouldUpdateChatCandidate) {
        nextState.chat_context_candidate = buildBrowserChatContextCandidate({
          viewportId: controlSessionId || instanceId,
          pageUrl: nextUrl,
          pageTitle: nextPageTitle,
        })
      }
    }
    if (options?.extraState) {
      for (const [key, value] of Object.entries(options.extraState)) {
        if (!Object.is(currentState[key], value)) {
          nextState[key] = value
        }
      }
    }
    if (Object.keys(nextState).length === 0) {
      return
    }
    updateViewportState(instanceId, nextState)
  }, [controlSessionId, effectiveCanvasBindMode, effectiveCanvasNodeId, effectiveCanvasTargetAiId, instanceId, updateViewportState])

  const syncViewportTitleFromPage = useCallback((pageTitle: string, pageUrl: string, faviconUrl?: string | null) => {
    if (!instanceId || !pageUrl) return

    const currentInstance = useStore.getState().getViewportById(instanceId)
    const instanceState = ((currentInstance?.state || {}) as Record<string, unknown>)
    const isManualTitleMode =
      instanceState.viewport_title_mode === 'manual' ||
      instanceState.browser_title_mode === 'manual'
    if (isManualTitleMode) {
      syncViewportNavigationState(pageUrl, { pageTitle, faviconUrl })
      return
    }

    const trimmedTitle = String(pageTitle || '').trim()
    const nextTitle = toBrowserTabTitle(pageTitle, pageUrl)
    syncViewportNavigationState(pageUrl, {
      pageTitle: trimmedTitle,
      faviconUrl,
      extraState: {
        viewport_title_mode: 'auto',
        browser_title_mode: 'auto',
        browser_last_auto_title: nextTitle,
        browser_last_title_source: trimmedTitle ? 'page_title' : 'url_hostname',
      },
    })
  }, [
    instanceId,
    syncViewportNavigationState,
  ])

  const flushPendingViewportStateSync = useCallback(() => {
    if (viewportStateSyncTimerRef.current !== null) {
      window.clearTimeout(viewportStateSyncTimerRef.current)
      viewportStateSyncTimerRef.current = null
    }
    const pending = pendingViewportStateSyncRef.current
    pendingViewportStateSyncRef.current = null
    pending?.()
  }, [])

  const scheduleViewportStateSync = useCallback((callback: () => void, immediate = false) => {
    pendingViewportStateSyncRef.current = callback
    if (immediate) {
      flushPendingViewportStateSync()
      return
    }
    if (viewportStateSyncTimerRef.current !== null) {
      window.clearTimeout(viewportStateSyncTimerRef.current)
    }
    viewportStateSyncTimerRef.current = window.setTimeout(() => {
      viewportStateSyncTimerRef.current = null
      const pending = pendingViewportStateSyncRef.current
      pendingViewportStateSyncRef.current = null
      pending?.()
    }, 220)
  }, [flushPendingViewportStateSync])

  useEffect(() => {
    return () => {
      flushPendingViewportStateSync()
    }
  }, [flushPendingViewportStateSync])

  const applyAIBrowserRuntimeState = useCallback((runtimeState: AIBrowserRuntimeState) => {
    const nextUrl = String(runtimeState.url || '').trim()
    const nextVisibleUrl = toVisibleBrowserStateUrl(nextUrl)
    const nextVisibleTitle = toVisibleBrowserStateTitle(runtimeState.title || '', nextUrl)
    const nextIsSecure = nextVisibleUrl.startsWith('https://')
    const locallyReadyUrl = String(lastLocallyReadyUrlRef.current || '').trim()
    const shouldPreserveLocalReady = Boolean(runtimeState.isLoading && nextUrl && locallyReadyUrl === nextUrl)
    const localCanGoBack = readWebviewBoolean(undefined, 'canGoBack')
    const localCanGoForward = readWebviewBoolean(undefined, 'canGoForward')

    setBrowserState((s) => {
      const currentUrl = String(s.url || '').trim()
      const preserveReadyForSameVisiblePage = shouldPreserveLocalReady && (!currentUrl || currentUrl === nextVisibleUrl)
      return mergeBrowserUiStateIfChanged(s, {
        url: nextVisibleUrl || s.url,
        title: nextVisibleTitle || s.title,
        canGoBack: preserveReadyForSameVisiblePage ? (localCanGoBack ?? s.canGoBack) : runtimeState.canGoBack,
        canGoForward: preserveReadyForSameVisiblePage ? (localCanGoForward ?? s.canGoForward) : runtimeState.canGoForward,
        isLoading: preserveReadyForSameVisiblePage ? false : runtimeState.isLoading,
        isSecure: nextVisibleUrl ? nextIsSecure : s.isSecure,
      })
    })

    if (!nextVisibleUrl) {
      return
    }

    setUrlInput((current) => (current === nextVisibleUrl ? current : nextVisibleUrl))
    scheduleViewportStateSync(() => {
      if (nextVisibleTitle) {
        syncViewportTitleFromPage(nextVisibleTitle, nextVisibleUrl, faviconUrlRef.current || null)
        return
      }
      syncViewportNavigationState(nextVisibleUrl, { faviconUrl: faviconUrlRef.current || null })
    }, true)
  }, [readWebviewBoolean, scheduleViewportStateSync, syncViewportNavigationState, syncViewportTitleFromPage, toVisibleBrowserStateTitle, toVisibleBrowserStateUrl])

  const syncBrowserUiFromAIBrowserState = useCallback(async (
    electronApi: KaitDesktopAPI,
    options?: { optimisticUrl?: string | null }
  ): Promise<void> => {
    if (!bridgeViewportId || !electronApi.aiBrowser?.getState) {
      return
    }

    const syncToken = ++aiBrowserStateSyncSeqRef.current
    const optimisticUrl = String(options?.optimisticUrl || '').trim()
    const optimisticVisibleUrl = toVisibleBrowserStateUrl(optimisticUrl)
    if (optimisticVisibleUrl) {
      clearLocalReadySignal()
      setBrowserState((s) => mergeBrowserUiStateIfChanged(s, {
        url: optimisticVisibleUrl,
        isLoading: true,
        isSecure: optimisticVisibleUrl.startsWith('https://'),
      }))
      setUrlInput((current) => (current === optimisticVisibleUrl ? current : optimisticVisibleUrl))
      scheduleViewportStateSync(() => {
        syncViewportNavigationState(optimisticVisibleUrl, { faviconUrl: null })
      }, true)
    }

    const deadline = Date.now() + AI_BROWSER_STATE_SYNC_WINDOW_MS
    while (syncToken === aiBrowserStateSyncSeqRef.current) {
      try {
        // The UI mirrors the tab the user sees. Desktop acknowledges a selection a frame later,
        // so an implicit read here could return the tab being left and write its URL into state.
        const activeTarget = retainedTabsRef.current.activeTarget()
        const stateResult = electronApi.aiBrowser.targetCommand
          ? await electronApi.aiBrowser.targetCommand(bridgeViewportId, 'get_state', activeTarget
            ? { target_id: activeTarget.target_id, target_generation: activeTarget.target_generation }
            : {})
          : await electronApi.aiBrowser.getState(bridgeViewportId)
        if (!stateResult || typeof stateResult !== 'object' || stateResult.success !== true) {
          return
        }

        const runtimeState: AIBrowserRuntimeState = {
          url: typeof stateResult.url === 'string' ? stateResult.url : '',
          title: typeof stateResult.title === 'string' ? stateResult.title : '',
          canGoBack: Boolean(stateResult.canGoBack),
          canGoForward: Boolean(stateResult.canGoForward),
          isLoading: Boolean(stateResult.isLoading),
        }
        applyAIBrowserRuntimeState(runtimeState)

        const urlMatches = !optimisticUrl || runtimeState.url === optimisticUrl
        if (urlMatches && !runtimeState.isLoading) {
          clearAIActivityResetTimer()
          setAiActivityLabel(null)
          return
        }
      } catch (err) {
        console.warn('[ChromiumBrowser] Failed to resync AI browser state:', err)
        return
      }

      if (Date.now() >= deadline) {
        return
      }
      await new Promise<void>((resolve) => {
        window.setTimeout(resolve, AI_BROWSER_STATE_SYNC_INTERVAL_MS)
      })
    }
  }, [applyAIBrowserRuntimeState, bridgeViewportId, clearAIActivityResetTimer, clearLocalReadySignal, scheduleViewportStateSync, syncViewportNavigationState, toVisibleBrowserStateUrl])

  const flushBrowserProfileSession = useCallback(async (reason = 'lifecycle'): Promise<void> => {
    if (incognito) return
    const api = getElectronAPI()
    const flushSession = api?.browser?.flushSession
    if (typeof flushSession !== 'function') return

    try {
      const result = await flushSession(profileName)
      if (result?.success === false) {
        console.warn(`[ChromiumBrowser] Failed to flush browser session during ${reason}:`, result.error)
      }
    } catch (error) {
      console.warn(`[ChromiumBrowser] Failed to flush browser session during ${reason}:`, error)
    }
  }, [incognito, profileName])

  const toInlineAttachmentFromScreenshot = useCallback((raw: string): BrowserBindingInlineAttachment | null => {
    const trimmed = String(raw || '').trim()
    if (!trimmed) return null

    if (trimmed.startsWith('data:')) {
      const commaIdx = trimmed.indexOf('base64,')
      if (commaIdx > 5) {
        const mimeType = trimmed.slice(5, commaIdx - 1) || 'image/png'
        const content = trimmed.slice(commaIdx + 7).trim()
        if (!content) return null
        return {
          type: 'inline_data',
          mime_type: mimeType,
          content_base64: content,
          filename: 'viewport_context.png',
        }
      }
    }

    // kait_desktop ai-browser-screenshot currently returns raw jpeg base64.
    return {
      type: 'inline_data',
      mime_type: 'image/jpeg',
      content_base64: trimmed,
      filename: 'viewport_context.jpg',
    }
  }, [])

  useEffect(() => {
    return () => {
      void flushBrowserProfileSession('renderer cleanup')
    }
  }, [flushBrowserProfileSession])

  // Get session partition on mount or mode change
  useEffect(() => {
    const api = getElectronAPI()
    if (!api) return
    let cancelled = false
    lastRequestedInitialUrlScopeRef.current = null
    setGuestContentsId(null)

    if (incognito) {
      // Use in-memory partition for incognito
      // Electron uses 'persist:' prefix for persistent partitions
      // Without prefix, it's in-memory only
      const randomId = Math.random().toString(36).substring(7)
      setPartition(`incognito_${randomId}`)
      console.log('[ChromiumBrowser] Switched to Incognito partition')
      setUrlInput('') // Clear URL bar for incognito home
    } else {
      api.browser.getPartition(profileName).then((p) => {
        if (cancelled) return
        console.log('[ChromiumBrowser] Using persistent partition:', p)
        setPartition(p)
      })
      // The profile chip shows the owner's account identity, not the raw partition key.
      void api.browser.getAccountProfile?.().then((profile) => {
        if (cancelled || !profile) return
        setAccountProfile({
          displayName: profile.displayName || null,
          avatarUrl: profile.avatarUrl || null,
        })
      }).catch(() => {})
    }

    return () => {
      cancelled = true
    }
  }, [profileName, incognito])

  useEffect(() => {
    if (!partition || guestContentsId || !webviewRef.current) return

    let cancelled = false
    let attempts = 0

    const trySyncGuestContentsId = () => {
      if (cancelled) return
      if (syncGuestContentsId()) return
      attempts += 1
      if (attempts >= 8) return
      window.setTimeout(trySyncGuestContentsId, 16)
    }

    trySyncGuestContentsId()
    return () => {
      cancelled = true
    }
  }, [guestContentsId, partition, syncGuestContentsId, webviewSrc])

  useEffect(() => {
    if (incognito || !partition) return
    const requestedScope = `${partition}::${initialNavigationUrl}`
    if (lastRequestedInitialUrlScopeRef.current === requestedScope) {
      return
    }
    const liveWebviewUrl = (() => {
      const currentWebview = webviewRef.current
      return readWebviewString(currentWebview, 'getURL').trim()
    })()
    const observedRuntimeUrl = String(lastObservedRuntimeUrlRef.current || '').trim()
    const comparableCandidates = [liveWebviewUrl, observedRuntimeUrl, webviewSrc]
    const comparableCurrentUrl =
      comparableCandidates.find((candidate) => !shouldApplyRequestedBrowserUrl(initialNavigationUrl, String(candidate || '').trim()))
      || comparableCandidates.find((candidate) => String(candidate || '').trim().length > 0)
      || ''

    if (shouldApplyRequestedBrowserUrl(initialNavigationUrl, comparableCurrentUrl)) {
      setWebviewSrc(initialNavigationUrl)
    }
    const initialVisibleUrl = toVisibleBrowserStateUrl(initialNavigationUrl)
    if (urlInput !== initialVisibleUrl) {
      setUrlInput(initialVisibleUrl)
    }
    lastRequestedInitialUrlScopeRef.current = requestedScope
  }, [incognito, initialNavigationUrl, partition, readWebviewString, toVisibleBrowserStateUrl, urlInput, webviewSrc])

  // Register for AI control when webview is ready
  useEffect(() => {
    const api = getElectronAPI()
    if (api?.aiBrowser.targetCommand) { setAiRegistered(retainedTabs.ready); return }
    if (!api || !partition || !bridgeViewportId || !guestContentsId) {
      setAiRegistered(false)
      setAiActivityLabel(null)
      clearAIActivityResetTimer()
      return
    }

    let cancelled = false
    setAiRegistered(false)

    // Register this webview for AI control
    const registerForAI = async () => {
      try {
        const result = await api.aiBrowser.register(bridgeViewportId, guestContentsId)
        if (!cancelled && result.success) {
          console.log('[ChromiumBrowser] Registered for AI control:', bridgeViewportId)
          setAiRegistered(true)
        }
      } catch (err) {
        console.error('[ChromiumBrowser] AI registration failed:', err)
      }
    }

    registerForAI()

    // Cleanup: unregister on unmount
    return () => {
      cancelled = true
      setAiRegistered(false)
      setAiActivityLabel(null)
      clearAIActivityResetTimer()
      api.aiBrowser.unregister(bridgeViewportId, guestContentsId).then(() => {
        console.log('[ChromiumBrowser] Unregistered AI control guest generation:', bridgeViewportId, guestContentsId)
      }).catch(() => {
        // Ignore errors on cleanup
      })
    }
  }, [bridgeViewportId, clearAIActivityResetTimer, guestContentsId, partition, retainedTabs.ready])

  // WebSocket connection for AI control commands from Python backend
  useEffect(() => {
    if (!aiRegistered || !partition || !bridgeViewportId || !activeControlTransportIdentity) return

    const api = getElectronAPI()
    if (!api) return

    let ws: WebSocket | null = null
    let reconnectTimeout: NodeJS.Timeout | null = null
    let isMounted = true

    // Live view: the owner's own screen, shared so another surface (a phone) can watch and
    // act on this same browser. It runs only while a watcher asks for it — capturing a
    // viewport is expensive and would otherwise compete with the AI control this socket
    // exists for. Frames are best-effort: a missed frame must never disturb control.
    let liveViewDemand = false
    let liveViewTimer: ReturnType<typeof setInterval> | null = null
    let liveViewInFlight = false
    let liveViewSeq = 0

    const stopLiveViewLoop = () => {
      if (liveViewTimer) {
        clearInterval(liveViewTimer)
        liveViewTimer = null
      }
      liveViewInFlight = false
    }

    const captureLiveFrame = async () => {
      if (!liveViewDemand || liveViewInFlight) return
      if (!isMounted || !ws || ws.readyState !== WebSocket.OPEN) return
      const liveApi = getElectronAPI()
      if (!liveApi) return
      liveViewInFlight = true
      try {
        const result = await liveApi.aiBrowser.screenshot(bridgeViewportId, { format: 'jpeg', quality: 55 })
        if (!result?.success || !result.screenshot) return
        // The tap coordinates the owner sends are in the frame's own pixel space, so the
        // frame must carry the size it was actually captured at. Reporting a preset size
        // here would make a tap land somewhere the owner did not aim.
        const width = Number(result.capturedWidth || result.width || 0)
        const height = Number(result.capturedHeight || result.height || 0)
        if (!width || !height) return
        const mimeType = typeof result.mimeType === 'string' && result.mimeType ? result.mimeType : 'image/jpeg'
        liveViewSeq += 1
        ws.send(JSON.stringify({
          type: 'event',
          event: 'live_frame',
          data: {
            image: `data:${mimeType};base64,${result.screenshot}`,
            width,
            height,
            url: typeof result.url === 'string' ? result.url : undefined,
            title: typeof result.title === 'string' ? result.title : undefined,
            seq: liveViewSeq,
            captured_at: new Date().toISOString(),
          },
        }))
      } catch {
        // A frame is best-effort; control on this socket must keep working.
      } finally {
        liveViewInFlight = false
      }
    }

    const startLiveViewLoop = () => {
      if (liveViewTimer) return
      liveViewTimer = setInterval(() => { void captureLiveFrame() }, 500)
    }

    const connect = async () => {
      if (!isMounted) return

      const wsUrl = await getWebSocketUrl(
        bridgeViewportId,
        effectiveCanvasBindMode,
        activeControlTransportIdentity.ownerProfileId || undefined,
        activeControlTransportIdentity.boundAiId || undefined,
        resolvedUserId || undefined
      )
      console.log('[ChromiumBrowser] Connecting WebSocket:', wsUrl)

      try {
        ws = new WebSocket(wsUrl)
        wsRef.current = ws

        ws.onopen = () => {
          const authenticate = () => {
            if (!isMounted || !ws || ws.readyState !== WebSocket.OPEN) return false
            const liveAuthToken = String((useStore.getState() as any).auth?.token || '').trim()
            const token = liveAuthToken || readStartupAuthToken()
            if (!token) return false
            ws.send(JSON.stringify({ type: 'auth', token }))
            return true
          }
          if (authenticate()) return

          let attempts = 0
          const waitForStartupAuth = () => {
            if (!isMounted || !ws || ws.readyState !== WebSocket.OPEN) return
            if (authenticate()) return
            attempts += 1
            if (attempts >= 40) {
              console.error('[ChromiumBrowser] Missing auth token for control WebSocket')
              ws.close(1008, 'authentication_required')
              return
            }
            window.setTimeout(waitForStartupAuth, 250)
          }
          window.setTimeout(waitForStartupAuth, 250)
        }

        ws.onclose = () => {
          console.log('[ChromiumBrowser] WebSocket disconnected')
          clearAIActivityResetTimer()
          setAiActivityLabel(null)
          setWsConnected(false)
          // Reconnect after 3 seconds
          if (isMounted) {
            reconnectTimeout = setTimeout(connect, 3000)
          }
        }

        ws.onerror = (err) => {
          console.error('[ChromiumBrowser] WebSocket error:', err)
        }

        ws.onmessage = async (event) => {
          try {
            const message = JSON.parse(event.data)

            if (message.event === 'authenticated') {
              return
            }

            // Handle connection confirmation
            if (message.type === 'connected') {
              console.log('[ChromiumBrowser] AI control ready:', message.viewport_id)
              clearAIActivityResetTimer()
              setAiActivityLabel(null)
              setWsConnected(true)
              void syncBrowserUiFromAIBrowserState(api)
              return
            }

            // Handle pong
            if (message.type === 'pong') {
              return
            }

            // Handle commands from backend
            if (message.command_type) {
              const command = message as BrowserCommand
              clearAIActivityResetTimer()
              setAiActivityLabel(toAIControlEventLabel(command.command_type))
              applyLocalCommandPointer(command)
              const response = normalizeBrowserCommandResponse(await retainedTabsRef.current.enqueue(() => handleCommand(command, api)))
              ws?.send(JSON.stringify({
                type: 'response',
                command_id: command.command_id,
                ...response,
              }))
              scheduleAIActivityReset(command.command_type === 'navigate' ? 1600 : 1200)
            }
          } catch (err) {
            console.error('[ChromiumBrowser] Message handling error:', err)
          }
        }
      } catch (err) {
        console.error('[ChromiumBrowser] WebSocket connection error:', err)
        if (isMounted) {
          reconnectTimeout = setTimeout(connect, 3000)
        }
      }
    }

    // Command handler - executes Electron IPC commands
    const handleCommand = async (
      command: BrowserCommand,
      electronApi: KaitDesktopAPI
    ): Promise<Record<string, unknown>> => {
      const { command_type } = command
      const params = command.params && typeof command.params === 'object' ? command.params : {}

      try {
        if (command_type === 'live_view_set') {
          // Start/stop sharing this screen with another surface. Handled before the generic
          // target-command bridge because this is a renderer-local capture loop, not a page
          // action: routed to the guest it would report success while capturing nothing.
          liveViewDemand = params.enabled === true
          if (liveViewDemand) startLiveViewLoop()
          else stopLiveViewLoop()
          return { success: true, data: { enabled: liveViewDemand } }
        }
        if (['tab_new', 'tab_select', 'tab_close'].includes(command_type)) {
          const result = await retainedTabsRef.current.runTabCommand(command_type, params)
          return { success: result.success === true, error: result.error, data: result }
        }
        if (electronApi.aiBrowser.targetCommand) {
          const result = await electronApi.aiBrowser.targetCommand(bridgeViewportId!, command_type, params)
          if (result.success && !['execute', 'list_targets', 'screenshot', 'overview'].includes(command_type)) void syncBrowserUiFromAIBrowserState(electronApi)
          // Keep exact producing target identity beside execute results for ref freshness.
          const data = result
          return { success: result.success === true, error: result.error, data }
        }
        if (params.kait_credential_origin !== undefined) {
          return { success: false, error: 'This Desktop bridge does not support origin-bound credential fill' }
        }
        switch (command_type) {
          case 'screenshot': {
            const rendererTimeoutMs = resolveRendererScreenshotCommandTimeoutMs(params)
            const settled = await runBrowserCommandWithRendererTimeout(
              () => electronApi.aiBrowser.screenshot(bridgeViewportId, params),
              rendererTimeoutMs,
            )
            const result = settled.timedOut
              ? buildRendererScreenshotTimeoutResponse(command, params, rendererTimeoutMs)
              : settled.value
            if (result.success) {
              const data = Object.fromEntries(
                Object.entries(result as Record<string, unknown>).filter(([key]) => !['success', 'error'].includes(key))
              )
              return { success: true, data }
            }
            const payload = (result || {}) as Record<string, unknown>
            const data = Object.fromEntries(
              Object.entries(payload).filter(([key]) => !['success', 'error'].includes(key))
            )
            return {
              success: false,
              ...(typeof payload.error === 'string' && payload.error.trim() ? { error: payload.error } : {}),
              ...(Object.keys(data).length > 0 ? { data } : {}),
            }
          }


          case 'overview': {
            const overviewApi = electronApi.aiBrowser.overview
            if (typeof overviewApi !== 'function') {
              return { success: false, error: 'Page overview capture is not available in this desktop shell' }
            }
            const rendererTimeoutMs = resolveRendererOverviewCommandTimeoutMs(params)
            const settled = await runBrowserCommandWithRendererTimeout(
              () => overviewApi(bridgeViewportId, params),
              rendererTimeoutMs,
            )
            const result = settled.timedOut
              ? buildRendererOverviewTimeoutResponse(command, params, rendererTimeoutMs)
              : settled.value
            if (result.success) {
              const data = Object.fromEntries(
                Object.entries(result as Record<string, unknown>).filter(([key]) => !['success', 'error'].includes(key))
              )
              return { success: true, data }
            }
            const payload = (result || {}) as Record<string, unknown>
            const data = Object.fromEntries(
              Object.entries(payload).filter(([key]) => !['success', 'error'].includes(key))
            )
            return {
              success: false,
              ...(typeof payload.error === 'string' && payload.error.trim() ? { error: payload.error } : {}),
              ...(Object.keys(data).length > 0 ? { data } : {}),
            }
          }

          case 'click': {
            const expectedTarget = (params.target && typeof params.target === 'object')
              ? params.target as Record<string, unknown>
              : (params.expectedTarget && typeof params.expectedTarget === 'object')
                ? params.expectedTarget as Record<string, unknown>
                : undefined
            const coordinateSpace = readBrowserCoordinateSpace(params)
            const basisFrameId = readBrowserBasisFrameId(params)
            const result = await electronApi.aiBrowser.click(
              bridgeViewportId,
              params.x as number,
              params.y as number,
              {
                button: params.button as string,
                target: expectedTarget,
                ...(coordinateSpace ? { coordinate_space: coordinateSpace } : {}),
                ...(basisFrameId ? { basis_frame_id: basisFrameId } : {}),
              }
            )
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'double_click': {
            const expectedTarget = (params.target && typeof params.target === 'object')
              ? params.target as Record<string, unknown>
              : (params.expectedTarget && typeof params.expectedTarget === 'object')
                ? params.expectedTarget as Record<string, unknown>
                : undefined
            const coordinateSpace = readBrowserCoordinateSpace(params)
            const basisFrameId = readBrowserBasisFrameId(params)
            const result = await electronApi.aiBrowser.doubleClick(
              bridgeViewportId,
              params.x as number,
              params.y as number,
              {
                button: params.button as string,
                target: expectedTarget,
                ...(coordinateSpace ? { coordinate_space: coordinateSpace } : {}),
                ...(basisFrameId ? { basis_frame_id: basisFrameId } : {}),
              }
            )
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'type': {
            const result = await electronApi.aiBrowser.type(
              bridgeViewportId,
              params.text as string
            )
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'key': {
            const result = await electronApi.aiBrowser.key(
              bridgeViewportId,
              params.key as string,
              params.modifiers as string[],
              params.repeat as number | undefined
            )
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'scroll': {
            const result = await electronApi.aiBrowser.scroll(
              bridgeViewportId,
              params.deltaX as number || 0,
              params.deltaY as number || 0
            )
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'navigate': {
            const result = await electronApi.aiBrowser.navigate(
              bridgeViewportId,
              params.url as string
            )
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi, {
                optimisticUrl: typeof params.url === 'string' ? params.url : null,
              })
            }
            return result
          }

          case 'go_back': {
            const result = await electronApi.aiBrowser.goBack(bridgeViewportId)
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'go_forward': {
            const result = await electronApi.aiBrowser.goForward(bridgeViewportId)
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'reload': {
            const result = await electronApi.aiBrowser.reload(bridgeViewportId)
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'get_state': {
            const result = await electronApi.aiBrowser.getState(bridgeViewportId)
            if (result.success) {
              applyAIBrowserRuntimeState({
                url: typeof result.url === 'string' ? result.url : '',
                title: typeof result.title === 'string' ? result.title : '',
                canGoBack: Boolean(result.canGoBack),
                canGoForward: Boolean(result.canGoForward),
                isLoading: Boolean(result.isLoading),
              })
              const data = Object.fromEntries(
                Object.entries(result as Record<string, unknown>).filter(([key]) => !['success', 'error'].includes(key))
              )
              return { success: true, data }
            }
            const payload = (result || {}) as Record<string, unknown>
            const data = Object.fromEntries(
              Object.entries(payload).filter(([key]) => !['success', 'error'].includes(key))
            )
            return {
              success: false,
              ...(typeof payload.error === 'string' && payload.error.trim() ? { error: payload.error } : {}),
              ...(Object.keys(data).length > 0 ? { data } : {}),
            }
          }

          case 'list_targets': {
            const result = await electronApi.aiBrowser.listTargets(bridgeViewportId)
            if (result.success) {
              return {
                success: true,
                data: {
                  targets: result.targets || [],
                },
              }
            }
            return { success: false, error: result.error }
          }

          case 'execute': {
            const result = await electronApi.aiBrowser.execute(
              bridgeViewportId,
              params.script as string
            )
            return result
          }

          case 'upload': {
            const uploadApi = electronApi.aiBrowser.upload
            if (typeof uploadApi !== 'function') {
              return { success: false, error: 'Upload is not available in this desktop shell', error_code: 'browser_upload_unavailable', sideEffectStarted: false, dispatch_state: 'not_dispatched' }
            }
            return uploadApi(bridgeViewportId, params as Parameters<NonNullable<typeof uploadApi>>[1])
          }

          case 'set_viewport_profile':
          case 'resize': {
            const setViewportProfileApi = electronApi.aiBrowser.setViewportProfile
            if (typeof setViewportProfileApi !== 'function') {
              return { success: false, error: 'AI browser viewport profile control is not available in this desktop shell' }
            }
            const profile = command_type === 'resize'
              ? {
                  mode: typeof params.mode === 'string' ? params.mode : 'fixed',
                  preset: typeof params.preset === 'string' ? params.preset : undefined,
                  width: params.width,
                  height: params.height,
                }
              : (params.viewport_profile && typeof params.viewport_profile === 'object'
                ? params.viewport_profile as Record<string, unknown>
                : params)
            const result = await setViewportProfileApi(bridgeViewportId, profile as Record<string, unknown>)
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'dialog_accept': {
            const dialogApi = electronApi.aiBrowser.dialogAccept
            if (typeof dialogApi !== 'function') {
              return { success: false, error: 'Dialog accept is not available in this desktop shell' }
            }
            const result = await dialogApi(bridgeViewportId, params)
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'dialog_dismiss': {
            const dialogApi = electronApi.aiBrowser.dialogDismiss
            if (typeof dialogApi !== 'function') {
              return { success: false, error: 'Dialog dismiss is not available in this desktop shell' }
            }
            const result = await dialogApi(bridgeViewportId, params)
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'click_and_collect_download': {
            const downloadApi = electronApi.aiBrowser.clickAndCollectDownload
            if (typeof downloadApi !== 'function') {
              return { success: false, error: 'Click-and-collect download is not available in this desktop shell' }
            }
            const point = params.point && typeof params.point === 'object'
              ? params.point as Record<string, unknown>
              : {}
            const x = Number(params.x ?? point.x)
            const y = Number(params.y ?? point.y)
            if (!Number.isFinite(x) || !Number.isFinite(y)) {
              return { success: false, error: 'click_and_collect_download requires point {x, y}' }
            }
            const result = await downloadApi(bridgeViewportId, x, y, params)
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          case 'mousemove':
          case 'mousedown':
          case 'mouseup':
          case 'mousewheel':
          case 'keydown':
          case 'keyup':
          case 'drag_and_drop': {
            const rawInput = electronApi.aiBrowser.rawInput
            if (typeof rawInput !== 'function') {
              return { success: false, error: `Raw browser input is not available for command: ${command_type}` }
            }
            const result = await rawInput(bridgeViewportId, command_type, params)
            if (result?.success) {
              void syncBrowserUiFromAIBrowserState(electronApi)
            }
            return result
          }

          default:
            return { success: false, error: `Unknown command: ${command_type}` }
        }
      } catch (err) {
        return { success: false, error: String(err) }
      }
    }

    connect()

    // Cleanup
    return () => {
      isMounted = false
      if (reconnectTimeout) {
        clearTimeout(reconnectTimeout)
      }
      if (ws) {
        ws.close()
      }
      clearAIActivityResetTimer()
      setAiActivityLabel(null)
      stopLiveViewLoop()
      wsRef.current = null
      setWsConnected(false)
    }
  }, [activeControlTransportIdentity, aiRegistered, applyAIBrowserRuntimeState, applyLocalCommandPointer, bridgeViewportId, clearAIActivityResetTimer, effectiveCanvasBindMode, effectiveCanvasTargetAiId, partition, resolvedUserId, scheduleAIActivityReset, syncBrowserUiFromAIBrowserState])

  // Setup webview event listeners
  useEffect(() => {
    const webview = webviewRef.current
    if (!webview || !partition) return

    const syncLoadedState = () => {
      const currentUrl = readWebviewString(webview, 'getURL')
      const visibleUrl = toVisibleBrowserStateUrl(currentUrl)
      const currentTitle = toVisibleBrowserStateTitle(readWebviewString(webview, 'getTitle'), currentUrl)
      const canGoBack = readWebviewBoolean(webview, 'canGoBack')
      const canGoForward = readWebviewBoolean(webview, 'canGoForward')
      const isSecure = visibleUrl.startsWith('https://')
      rememberLocalReadyUrl(currentUrl)

      setBrowserState((s) => mergeBrowserUiStateIfChanged(s, {
        isLoading: false,
        url: visibleUrl || s.url,
        title: currentTitle || s.title,
        isSecure: visibleUrl ? isSecure : s.isSecure,
        canGoBack: canGoBack ?? s.canGoBack,
        canGoForward: canGoForward ?? s.canGoForward,
      }))

      if (visibleUrl) {
        scheduleViewportStateSync(() => {
          syncViewportTitleFromPage(currentTitle, visibleUrl, faviconUrlRef.current)
        }, true)
      }
    }

    const handleDidStartLoading = () => {
      const currentUrl = readWebviewString(webview, 'getURL')
      const locallyReadyUrl = String(lastLocallyReadyUrlRef.current || '').trim()
      const mainFrameLoading = readWebviewLoadingState(webview)
      if (shouldIgnoreLateLoadingPulse(currentUrl, locallyReadyUrl, mainFrameLoading)) {
        return
      }

      clearLocalReadySignal()
      faviconUrlRef.current = ''
      setBrowserState((s) => mergeBrowserUiStateIfChanged(s, { isLoading: true, faviconUrl: '' }))
    }

    const handleDidStopLoading = () => {
      syncLoadedState()
    }

    const handleDidNavigate = (e: any) => {
      lastObservedRuntimeUrlRef.current = String(e.url || '').trim() || null
      const visibleUrl = toVisibleBrowserStateUrl(e.url)
      const isSecure = visibleUrl.startsWith('https://')
      setBrowserState((s) => mergeBrowserUiStateIfChanged(s, {
        url: visibleUrl,
        isSecure,
        canGoBack: readWebviewBoolean(webview, 'canGoBack') ?? s.canGoBack,
        canGoForward: readWebviewBoolean(webview, 'canGoForward') ?? s.canGoForward,
      }))
      setUrlInput((current) => (current === visibleUrl ? current : visibleUrl))
      scheduleViewportStateSync(() => {
        syncViewportNavigationState(visibleUrl, { faviconUrl: null })
      })
    }

    const handleDidNavigateInPage = (e: any) => {
      lastObservedRuntimeUrlRef.current = String(e.url || '').trim() || null
      const visibleUrl = toVisibleBrowserStateUrl(e.url)
      const isSecure = visibleUrl.startsWith('https://')
      setBrowserState((s) => mergeBrowserUiStateIfChanged(s, {
        url: visibleUrl,
        isSecure,
        canGoBack: readWebviewBoolean(webview, 'canGoBack') ?? s.canGoBack,
        canGoForward: readWebviewBoolean(webview, 'canGoForward') ?? s.canGoForward,
      }))
      setUrlInput((current) => (current === visibleUrl ? current : visibleUrl))
      scheduleViewportStateSync(() => {
        syncViewportNavigationState(visibleUrl, { faviconUrl: null })
      })
    }

    const handlePageTitleUpdated = (e: any) => {
      const currentUrl = readWebviewString(webview, 'getURL')
      const visibleUrl = toVisibleBrowserStateUrl(currentUrl)
      const visibleTitle = toVisibleBrowserStateTitle(e.title, currentUrl)
      setBrowserState((s) => mergeBrowserUiStateIfChanged(s, { title: visibleTitle }))
      if (visibleUrl) {
        scheduleViewportStateSync(() => {
          syncViewportTitleFromPage(visibleTitle, visibleUrl, faviconUrlRef.current)
        })
      }
    }

    const handlePageFaviconUpdated = (e: Event) => {
      const faviconUrl = toFirstFaviconUrl(e as { favicons?: unknown })
      const currentUrl = readWebviewString(webview, 'getURL')
      const visibleUrl = toVisibleBrowserStateUrl(currentUrl)
      const currentTitle = toVisibleBrowserStateTitle(readWebviewString(webview, 'getTitle'), currentUrl)
      const previousFaviconUrl = faviconUrlRef.current
      const nextFaviconUrl = faviconUrl || ''
      faviconUrlRef.current = nextFaviconUrl
      setBrowserState((s) => mergeBrowserUiStateIfChanged(s, { faviconUrl: nextFaviconUrl }))
      if (visibleUrl && previousFaviconUrl !== nextFaviconUrl) {
        scheduleViewportStateSync(() => {
          syncViewportTitleFromPage(currentTitle, visibleUrl, faviconUrl)
        })
      }
    }

    const handleDidFailLoad = (e: any) => {
      const errorCode = typeof e?.errorCode === 'number' ? e.errorCode : null
      const errorDescription = String(e?.errorDescription || 'Unknown load error')
      const validatedUrl = String(e?.validatedURL || '')
      const isMainFrame = e?.isMainFrame !== false

      setBrowserState((s) => mergeBrowserUiStateIfChanged(s, { isLoading: false }))

      if (!isMainFrame) {
        return
      }

      if (errorCode === -3 || /ERR_ABORTED/i.test(errorDescription)) {
        console.debug('[ChromiumBrowser] Navigation aborted:', {
          errorCode,
          errorDescription,
          url: validatedUrl,
        })
        return
      }

      console.error('[ChromiumBrowser] Load failed:', {
        errorCode,
        errorDescription,
        url: validatedUrl,
      })
    }

    const handleDomReady = () => {
      syncGuestContentsId()
      syncLoadedState()
    }

    const handleDidFinishLoad = () => {
      syncGuestContentsId()
      syncLoadedState()
    }

    const handleDidFrameFinishLoad = (e: any) => {
      if (e?.isMainFrame === false) return
      syncGuestContentsId()
      syncLoadedState()
    }

    // Context menu handler - enables right-click menu in webview
    const handleContextMenu = (e: Event) => {
      const contextEvent = e as any
      console.log('[ChromiumBrowser] Context menu:', {
        x: contextEvent.params?.x,
        y: contextEvent.params?.y,
        selectionText: contextEvent.params?.selectionText,
        linkURL: contextEvent.params?.linkURL,
        srcURL: contextEvent.params?.srcURL,
      })

      // Dispatch custom event for external handling (e.g., Binding AI context menu)
      const customEvent = new CustomEvent('webview:context-menu', {
        bubbles: true,
        detail: {
          x: contextEvent.params?.x || 0,
          y: contextEvent.params?.y || 0,
          selectionText: contextEvent.params?.selectionText || '',
          linkURL: contextEvent.params?.linkURL || '',
          srcURL: contextEvent.params?.srcURL || '',
          pageURL: contextEvent.params?.pageURL || readWebviewString(webview, 'getURL') || '',
          pageTitle: contextEvent.params?.pageTitle || readWebviewString(webview, 'getTitle') || '',
          viewportId: bindingViewportId,
        }
      })
      webview.dispatchEvent(customEvent)
    }

    let restoreStateCancelled = false
    let restoreStateAttempts = 0
    let lastRestoreSnapshotKey = ''
    let stableRestoreSnapshotCount = 0
    const MAX_RESTORED_READY_STATE_ATTEMPTS = 40

    const trySyncRestoredReadyState = () => {
      if (restoreStateCancelled) return

      const mainFrameLoading = readWebviewLoadingState(webview)
      const restoredReadyAction = resolveRestoredReadyStateAction(mainFrameLoading)
      if (restoredReadyAction === 'sync_loaded') {
        syncGuestContentsId(webview)
        syncLoadedState()
        return
      }

      if (restoredReadyAction === 'wait_for_load') {
        return
      }

      const currentUrl = readWebviewString(webview, 'getURL')
      const currentTitle = readWebviewString(webview, 'getTitle')
      if (currentUrl) {
        const visibleUrl = toVisibleBrowserStateUrl(currentUrl)
        const visibleTitle = toVisibleBrowserStateTitle(currentTitle, currentUrl)
        const isSecure = visibleUrl.startsWith('https://')
        setBrowserState((s) => mergeBrowserUiStateIfChanged(s, {
          url: visibleUrl,
          title: visibleTitle || s.title,
          isSecure,
        }))
        setUrlInput((current) => (current === visibleUrl ? current : visibleUrl))

        const snapshotKey = `${visibleUrl}\n${visibleTitle}`
        if (snapshotKey === lastRestoreSnapshotKey) {
          stableRestoreSnapshotCount += 1
        } else {
          lastRestoreSnapshotKey = snapshotKey
          stableRestoreSnapshotCount = 1
        }
      } else {
        lastRestoreSnapshotKey = ''
        stableRestoreSnapshotCount = 0
      }

      restoreStateAttempts += 1
      if (currentUrl && (stableRestoreSnapshotCount >= 2 || restoreStateAttempts >= MAX_RESTORED_READY_STATE_ATTEMPTS)) {
        syncGuestContentsId(webview)
        syncLoadedState()
        return
      }
      if (restoreStateAttempts >= MAX_RESTORED_READY_STATE_ATTEMPTS) {
        return
      }
      window.setTimeout(trySyncRestoredReadyState, 32)
    }

    // Add listeners
    webview.addEventListener('did-start-loading', handleDidStartLoading)
    webview.addEventListener('did-stop-loading', handleDidStopLoading)
    webview.addEventListener('dom-ready', handleDomReady as EventListener)
    webview.addEventListener('did-finish-load', handleDidFinishLoad as EventListener)
    webview.addEventListener('did-frame-finish-load', handleDidFrameFinishLoad as EventListener)
    webview.addEventListener('did-navigate', handleDidNavigate as EventListener)
    webview.addEventListener('did-navigate-in-page', handleDidNavigateInPage as EventListener)
    webview.addEventListener('page-title-updated', handlePageTitleUpdated as EventListener)
    webview.addEventListener('page-favicon-updated', handlePageFaviconUpdated)
    webview.addEventListener('did-fail-load', handleDidFailLoad as EventListener)
    webview.addEventListener('context-menu', handleContextMenu as EventListener)

    trySyncRestoredReadyState()

    return () => {
      restoreStateCancelled = true
      webview.removeEventListener('did-start-loading', handleDidStartLoading)
      webview.removeEventListener('did-stop-loading', handleDidStopLoading)
      webview.removeEventListener('dom-ready', handleDomReady as EventListener)
      webview.removeEventListener('did-finish-load', handleDidFinishLoad as EventListener)
      webview.removeEventListener('did-frame-finish-load', handleDidFrameFinishLoad as EventListener)
      webview.removeEventListener('did-navigate', handleDidNavigate as EventListener)
      webview.removeEventListener('did-navigate-in-page', handleDidNavigateInPage as EventListener)
      webview.removeEventListener('page-title-updated', handlePageTitleUpdated as EventListener)
      webview.removeEventListener('page-favicon-updated', handlePageFaviconUpdated)
      webview.removeEventListener('did-fail-load', handleDidFailLoad as EventListener)
      webview.removeEventListener('context-menu', handleContextMenu as EventListener)
    }
  }, [
    bindingViewportId,
    retainedTabs.activeSlotId,
    clearLocalReadySignal,
    flushPendingViewportStateSync,
    partition,
    rememberLocalReadyUrl,
    scheduleViewportStateSync,
    syncViewportNavigationState,
    syncViewportTitleFromPage,
    syncGuestContentsId,
    readWebviewBoolean,
    readWebviewLoadingState,
    readWebviewString,
    toVisibleBrowserStateTitle,
    toVisibleBrowserStateUrl,
    webviewSrc,
  ])

  useEffect(() => {
    if (!hasTargetBridge) return
    clearLocalReadySignal()
    lastObservedRuntimeUrlRef.current = null
    faviconUrlRef.current = ''
    if (pendingNavigationTimerRef.current !== null) window.clearTimeout(pendingNavigationTimerRef.current)
    pendingNavigationTimerRef.current = null
    pendingNavigationTargetRef.current = null
    const api = getElectronAPI()
    if (api && retainedTabs.activeSlotId) void syncBrowserUiFromAIBrowserState(api)
  }, [hasTargetBridge, retainedTabs.activeSlotId, clearLocalReadySignal, syncBrowserUiFromAIBrowserState])

  // Navigation actions
  // Applies the deferred Electron <webview> navigation. Setting `webview.src`
  // synchronously kicks off native guest navigation and can block the renderer
  // for hundreds of ms, so navigate() hands this off to a post-frame macrotask
  // (below) instead of running it inside the discrete input event handler.
  const flushPendingNavigation = useCallback(() => {
    pendingNavigationTimerRef.current = null
    const targetUrl = pendingNavigationTargetRef.current
    pendingNavigationTargetRef.current = null
    if (!targetUrl || disposedRef.current) return
    const liveWebview = webviewRef.current
    if (liveWebview) {
      liveWebview.src = targetUrl
    }
    if (getElectronAPI()?.aiBrowser.targetCommand) {
      retainedTabsRef.current.setActiveSrc(targetUrl)
      if (retainedTabsRef.current.activeSlotId === 'initial') setWebviewSrc(targetUrl)
    } else setWebviewSrc(targetUrl)
  }, [])

  const navigate = useCallback((url: string) => {
    // Internal pages never reach the webview. Opening settings here keeps the address
    // bar contract honest without a substrate round-trip that would bounce it back.
    if (isKaitBrowserSettingsUrl(url)) {
      setShowBrowserSettingsPage(true)
      return
    }
    const webview = webviewRef.current
    if (!webview) return

    clearLocalReadySignal()

    let targetUrl = toKaitBrowserNavigationUrl(url.trim())
    if (!/^[a-zA-Z][a-zA-Z\\d+.-]*:/.test(targetUrl)) {
      // Check if it looks like a URL
      if (targetUrl.includes('.') && !targetUrl.includes(' ')) {
        targetUrl = `https://${targetUrl}`
      } else {
        // Treat as search query
        targetUrl = `https://www.google.com/search?q=${encodeURIComponent(targetUrl)}`
      }
    }

    const visibleUrl = toVisibleBrowserStateUrl(targetUrl)
    // Reflect the requested navigation in lightweight UI state synchronously so
    // the interaction presents a frame immediately (address bar + loading state).
    setUrlInput((current) => (current === visibleUrl ? current : visibleUrl))
    setBrowserState((s) => mergeBrowserUiStateIfChanged(s, {
      url: visibleUrl,
      title: toVisibleBrowserStateTitle('', targetUrl) || s.title,
      isLoading: true,
      isSecure: visibleUrl.startsWith('https://'),
    }))
    // Hand the blocking native <webview> navigation to a post-frame macrotask so
    // it does not stall interaction→frame latency. Rapid navigations coalesce to
    // the latest requested target.
    pendingNavigationTargetRef.current = targetUrl
    if (pendingNavigationTimerRef.current === null) {
      pendingNavigationTimerRef.current = window.setTimeout(flushPendingNavigation, 0)
    }
  }, [clearLocalReadySignal, flushPendingNavigation, toVisibleBrowserStateTitle, toVisibleBrowserStateUrl])

  useEffect(() => () => {
    if (pendingNavigationTimerRef.current !== null) {
      window.clearTimeout(pendingNavigationTimerRef.current)
      pendingNavigationTimerRef.current = null
    }
  }, [])

  const goBack = useCallback(() => {
    clearLocalReadySignal()
    webviewRef.current?.goBack()
  }, [clearLocalReadySignal])

  const goForward = useCallback(() => {
    clearLocalReadySignal()
    webviewRef.current?.goForward()
  }, [clearLocalReadySignal])

  const reload = useCallback(() => {
    clearLocalReadySignal()
    webviewRef.current?.reload()
  }, [clearLocalReadySignal])

  const goHome = useCallback(() => {
    navigate(initialUrl)
  }, [navigate, initialUrl])

  const navigateFromSettingsPage = useCallback((target: string) => {
    setShowBrowserSettingsPage(false)
    navigate(target)
  }, [navigate])

  // Clicking a pinned extension icon must behave like Chrome: the extension's own popup
  // opens when it declares one, otherwise its click handler fires. Both paths live in the
  // main process, so the renderer only supplies the anchor rectangle.
  const openStoreExtensionPopup = useCallback(
    (extensionId: string, anchor: DOMRect) => {
      const api = getElectronAPI()
      if (!api?.browser?.storeExtensions?.openPopup) return
      void api.browser.storeExtensions
        .openPopup(profileName, extensionId, {
          x: Math.round(anchor.x),
          y: Math.round(anchor.y),
          width: Math.round(anchor.width),
          height: Math.round(anchor.height),
        })
        .catch(() => {
          // A failed popup must not disturb browsing; the extension simply stays closed.
        })
    },
    [profileName]
  )

  const closeBindingBubble = useCallback(() => {
    setBindingRequest(null)
  }, [setBindingRequest])

  const resolveBindingRuntimeContext = useCallback(async () => {
    const api = getElectronAPI()
    if (!api?.aiBrowser?.execute || !bridgeViewportId) {
      return null
    }
    return fetchBrowserRuntimeContext(api.aiBrowser.execute, bridgeViewportId)
  }, [bridgeViewportId])

  const resolveBindingContextImage = useCallback(async () => {
    const api = getElectronAPI()
    if (!api?.aiBrowser?.screenshot || !bridgeViewportId) return null
    try {
      if (api.aiBrowser.execute) {
        await waitForStableCaptureContext({
          resolveRuntimeContext: () => fetchBrowserRuntimeContext(api.aiBrowser.execute, bridgeViewportId),
        })
      }
      const result = await api.aiBrowser.screenshot(bridgeViewportId)
      if (!result?.success || typeof result.screenshot !== 'string' || result.screenshot.length === 0) {
        return null
      }
      return toInlineAttachmentFromScreenshot(result.screenshot)
    } catch {
      return null
    }
  }, [bridgeViewportId, toInlineAttachmentFromScreenshot])

  const applyBindingPayload = useCallback(async (payload: string, mode: 'replace' | 'append'): Promise<boolean> => {
    const api = getElectronAPI()
    if (!api?.aiBrowser?.execute || !bridgeViewportId) {
      await navigator.clipboard?.writeText(payload)
      return false
    }

    try {
      const result = await api.aiBrowser.execute(bridgeViewportId, buildBrowserBindingApplyScript(payload, mode))
      const scriptResult = (result?.result || {}) as { success?: boolean }
      const success = result?.success === true && scriptResult.success !== false
      if (!success) {
        await navigator.clipboard?.writeText(payload)
      }
      return success
    } catch (err) {
      console.error('[ChromiumBrowser] Binding apply failed:', err)
      await navigator.clipboard?.writeText(payload)
      return false
    }
  }, [bridgeViewportId])

  const matchesViewportId = useCallback((incomingViewportId: string): boolean => {
    if (!incomingViewportId) return false
    if (bindingViewportId && incomingViewportId === bindingViewportId) return true
    if (instanceId && incomingViewportId === instanceId) return true
    if (controlSessionId && incomingViewportId === controlSessionId) return true
    return false
  }, [bindingViewportId, controlSessionId, instanceId])

  useEffect(() => {
    const handleBindingRequest = (event: Event) => {
      const detail = (event as CustomEvent<BrowserBindingRequestDetail>).detail
      if (!detail || detail.viewportType !== 'browser') return
      if (!matchesViewportId(detail.viewportId)) return
      bindingRequestSeqRef.current += 1
      setBindingRequest({
        id: bindingRequestSeqRef.current,
        detail,
      })
    }

    const handleBindingApply = (event: Event) => {
      const detail = (event as CustomEvent<BrowserBindingApplyDetail>).detail
      if (!detail || !matchesViewportId(detail.viewportId)) return
      void applyBindingPayload(detail.payload, detail.mode)
    }

    window.addEventListener(BROWSER_BINDING_REQUEST_EVENT, handleBindingRequest as EventListener)
    window.addEventListener(BROWSER_BINDING_APPLY_EVENT, handleBindingApply as EventListener)
    return () => {
      window.removeEventListener(BROWSER_BINDING_REQUEST_EVENT, handleBindingRequest as EventListener)
      window.removeEventListener(BROWSER_BINDING_APPLY_EVENT, handleBindingApply as EventListener)
    }
  }, [applyBindingPayload, matchesViewportId])

  const handleUrlSubmit = useCallback((e: FormEvent) => {
    e.preventDefault()
    if (urlInput.trim()) {
      navigate(urlInput)
    }
  }, [urlInput, navigate])

  const ensurePageTranslationEnabled = useCallback(async (): Promise<boolean> => {
    const api = getElectronAPI()
    if (!api?.browser?.extensions?.update) return false
    try {
      const result = await api.browser.extensions.update(profileName, PAGE_TRANSLATION_EXTENSION_ID, {
        requestedEnabled: true,
      })
      if (result?.success === true) return true
      console.warn('[ChromiumBrowser] Failed to enable page translation runtime:', result?.error)
    } catch (error) {
      console.warn('[ChromiumBrowser] Failed to enable page translation runtime:', error)
    }
    return false
  }, [profileName])

  const loadTranslationState = useCallback(async (currentUrl: string) => {
    const requestId = translationStateRequestSeqRef.current + 1
    translationStateRequestSeqRef.current = requestId
    if (incognito || !currentUrl.trim()) {
      setTranslationState(null)
      return
    }

    const api = getElectronAPI()
    if (!api?.browser?.translation?.getState) {
      setTranslationState(null)
      return
    }

    try {
      const result = await api.browser.translation.getState(profileName, currentUrl)
      if (translationStateRequestSeqRef.current !== requestId) return
      if (!result?.success) {
        setTranslationState(null)
        return
      }
      let translated = result.translated === true
      let canRestore = result.canRestore === true
      let detectedLanguage = normalizeTranslationLanguage(result.detectedLanguage, '')
      let sourceLanguage = normalizeTranslationLanguage(result.sourceLanguage, detectedLanguage)
      let currentPageLanguage = normalizeTranslationLanguage(result.currentPageLanguage, '')
      const requestedTargetLanguage = normalizeTranslationLanguage(result.targetLanguage || 'ko', 'ko')
      let targetLanguage = resolveBrowserTranslationTarget(sourceLanguage || detectedLanguage, requestedTargetLanguage)
      let reason = String(result.reason || '')
      let translationRuntimeInspectionFailed = false

      if (api.aiBrowser?.execute && bridgeViewportId && result.effectiveEnabled === true && result.canTranslate === true) {
        const executeInBrowser = (viewportId?: string, script?: string) => api.aiBrowser.execute(viewportId || '', script || '')
        try {
          const injectedState = await getInjectedPageTranslationState(
            executeInBrowser,
            bridgeViewportId,
            targetLanguage
          )
          if (translationStateRequestSeqRef.current !== requestId) return
          if (injectedState) {
            translated = injectedState.translated === true
            canRestore = injectedState.translated === true
            detectedLanguage = normalizeTranslationLanguage(injectedState.detectedLanguage, detectedLanguage)
            sourceLanguage = normalizeTranslationLanguage(injectedState.sourceLanguage, detectedLanguage || sourceLanguage)
            currentPageLanguage = normalizeTranslationLanguage(injectedState.currentPageLanguage, currentPageLanguage)
            targetLanguage = resolveBrowserTranslationTarget(sourceLanguage || detectedLanguage, injectedState.targetLanguage || targetLanguage)
            if (translated) {
              reason = `This page is translated to ${targetLanguage}.`
            }
          }
        } catch (error) {
          translationRuntimeInspectionFailed = true
          if (isTranslationRuntimeUnavailableError(error)) {
            logTranslationRuntimeUnavailable('Injected translation state inspection skipped', error)
          } else {
            console.warn('[ChromiumBrowser] Failed to inspect injected translation state:', error)
          }
          if (result.canTranslate === true) {
            reason = 'Page translation runtime is not ready for this page yet.'
          }
        }
      }

      const canTranslate = result.canTranslate === true && !translated
      const autoTranslate = shouldAutoTranslateBrowserPage({
        effectiveEnabled: result.effectiveEnabled === true,
        canTranslate,
        translated,
        neverTranslate: result.neverTranslate === true,
        alwaysTranslate: result.alwaysTranslate === true,
        sourceLanguage: sourceLanguage || detectedLanguage,
        targetLanguage: result.alwaysTranslate === true ? targetLanguage : requestedTargetLanguage,
      })
      if (!translated && canTranslate && result.effectiveEnabled === true && !translationRuntimeInspectionFailed) {
        const sourceLabel = sourceLanguage || detectedLanguage || 'foreign'
        reason = autoTranslate && !result.alwaysTranslate
          ? `Auto-translation ready: ${sourceLabel} → ${targetLanguage}.`
          : `Ready to translate ${sourceLabel} → ${targetLanguage}.`
      }

      setTranslationState({
        effectiveEnabled: result.effectiveEnabled === true,
        translated,
        targetLanguage,
        detectedLanguage,
        sourceLanguage,
        currentPageLanguage,
        autoTranslate,
        currentUrl: String(result.currentUrl || currentUrl),
        originalUrl: typeof result.originalUrl === 'string' ? result.originalUrl : null,
        translatedUrl: typeof result.translatedUrl === 'string' ? result.translatedUrl : null,
        hostname: String(result.hostname || ''),
        alwaysTranslate: result.alwaysTranslate === true,
        neverTranslate: result.neverTranslate === true,
        canTranslate,
        canRestore,
        reason,
      })
    } catch {
      if (translationStateRequestSeqRef.current === requestId) {
        setTranslationState(null)
      }
    }
  }, [bridgeViewportId, ensurePageTranslationEnabled, incognito, profileName])

  useEffect(() => {
    if (showProfileMenu) return
    void loadTranslationState(browserState.url)
  }, [browserState.url, loadTranslationState, showProfileMenu])

  const runPrimaryTranslationAction = useCallback(async () => {
    if (incognito) return
    const currentUrl = browserState.url.trim()
    if (!currentUrl) return

    const api = getElectronAPI()
    if (!api?.browser?.translation || !api?.aiBrowser?.execute || !bridgeViewportId) return

    if (!translationState) return
    if (translationState.neverTranslate) return
    if (!translationState.canRestore && !translationState.canTranslate) return

    if (!translationState.effectiveEnabled) {
      const enabled = await ensurePageTranslationEnabled()
      if (!enabled) {
        setShowTranslationMenu(false)
        setShowProfileMenu(false)
        setShowExtensionsMenu(true)
        return
      }
    }

    try {
      const executeInBrowser = (viewportId?: string, script?: string) => api.aiBrowser.execute(viewportId || '', script || '')
      if (translationState?.canRestore) {
        const targetLanguage = translationState.targetLanguage || 'ko'
        autoTranslatePageKeyRef.current = `${currentUrl}::${targetLanguage}`
        await restoreTranslatedPageInWebview(
          executeInBrowser,
          bridgeViewportId,
          targetLanguage
        )
      } else {
        const targetLanguage = translationState?.targetLanguage || 'ko'
        await translatePageInWebview(
          executeInBrowser,
          bridgeViewportId,
          targetLanguage
        )
        autoTranslatePageKeyRef.current = `${currentUrl}::${targetLanguage}`
      }
      setShowTranslationMenu(false)
      await loadTranslationState(currentUrl)
    } catch (error) {
      if (isTranslationRuntimeUnavailableError(error)) {
        logTranslationRuntimeUnavailable('Page translation action skipped', error)
      } else {
        console.warn('[ChromiumBrowser] Page translation action failed:', error)
      }
    }
  }, [browserState.url, bridgeViewportId, ensurePageTranslationEnabled, incognito, loadTranslationState, translationState])

  useEffect(() => {
    if (incognito || !bridgeViewportId || !translationState?.autoTranslate) {
      return
    }
    if (translationState.translated || !translationState.canTranslate) {
      return
    }

    const api = getElectronAPI()
    if (!api?.aiBrowser?.execute) return
    const executeInBrowser = (viewportId?: string, script?: string) => api.aiBrowser.execute(viewportId || '', script || '')

    const autoTranslateKey = `${browserState.url}::${translationState.targetLanguage || 'ko'}`
    if (autoTranslatePageKeyRef.current === autoTranslateKey) {
      return
    }
    autoTranslatePageKeyRef.current = autoTranslateKey

    let disposed = false
    void translatePageInWebview(
      executeInBrowser,
      bridgeViewportId,
      translationState.targetLanguage || 'ko'
    )
      .then(() => {
        if (!disposed) {
          return loadTranslationState(browserState.url)
        }
        return null
      })
      .catch((error) => {
        if (isTranslationRuntimeUnavailableError(error)) {
          logTranslationRuntimeUnavailable('Auto-translation skipped', error)
        } else {
          console.warn('[ChromiumBrowser] Auto-translation failed:', error)
        }
        if (!disposed && autoTranslatePageKeyRef.current === autoTranslateKey) {
          setTranslationState((current) => {
            if (!current || `${current.currentUrl || browserState.url}::${current.targetLanguage || 'ko'}` !== autoTranslateKey) {
              return current
            }
            return {
              ...current,
              autoTranslate: false,
              reason: 'Page translation runtime is not ready for this page yet.',
            }
          })
        }
      })

    return () => {
      disposed = true
    }
  }, [
    browserState.url,
    bridgeViewportId,
    incognito,
    loadTranslationState,
    translationState?.autoTranslate,
    translationState?.canTranslate,
    translationState?.targetLanguage,
    translationState?.translated,
  ])

  const setSiteTranslationPreference = useCallback(async (mode: 'always' | 'never' | 'default') => {
    const api = getElectronAPI()
    const hostname = translationState?.hostname || ''
    if (!api?.browser?.translation?.setSitePreference || !hostname) return
    if (mode === 'always') {
      await ensurePageTranslationEnabled()
    }
    const result = await api.browser.translation.setSitePreference(profileName, hostname, mode)
    if (result?.success) {
      await loadTranslationState(browserState.url)
    }
  }, [browserState.url, ensurePageTranslationEnabled, loadTranslationState, profileName, translationState?.hostname])

  const ensureContentBlockingEnabled = useCallback(async (currentUrl?: string): Promise<boolean> => {
    const api = getElectronAPI()
    if (!api?.browser?.extensions?.update) return false
    try {
      const result = await api.browser.extensions.update(profileName, CONTENT_BLOCKING_EXTENSION_ID, {
        requestedEnabled: true,
      })
      if (result?.success !== true) {
        console.warn('[ChromiumBrowser] Failed to enable content blocking runtime:', result?.error)
        return false
      }

      if (api.browser.contentBlocking?.getState) {
        const refreshed = await api.browser.contentBlocking.getState(profileName, currentUrl || browserState.url)
        return refreshed?.success === true && refreshed.effectiveEnabled === true
      }
      return true
    } catch (error) {
      console.warn('[ChromiumBrowser] Failed to enable content blocking runtime:', error)
      return false
    }
  }, [browserState.url, profileName])

  const loadContentBlockingState = useCallback(async (currentUrl: string) => {
    const requestId = contentBlockingStateRequestSeqRef.current + 1
    contentBlockingStateRequestSeqRef.current = requestId
    if (incognito || !currentUrl.trim()) {
      setContentBlockingState(null)
      return
    }
    const api = getElectronAPI()
    if (!api?.browser?.contentBlocking?.getState) {
      setContentBlockingState(null)
      return
    }
    try {
      const result = await api.browser.contentBlocking.getState(profileName, currentUrl)
      if (contentBlockingStateRequestSeqRef.current !== requestId) return
      if (!result?.success) {
        setContentBlockingState(null)
        return
      }
      setContentBlockingState({
        hostname: String(result.hostname || ''),
        effectiveEnabled: result.effectiveEnabled === true,
        pausedForSite: result.pausedForSite === true,
        activeOnSite: result.activeOnSite === true,
        siteBlockedRequestCount: Number(result.siteBlockedRequestCount || 0),
        reason: String(result.reason || ''),
      })
    } catch {
      if (contentBlockingStateRequestSeqRef.current === requestId) {
        setContentBlockingState(null)
      }
    }
  }, [incognito, profileName])

  useEffect(() => {
    if (showProfileMenu) return
    void loadContentBlockingState(browserState.url)
  }, [browserState.url, loadContentBlockingState, showProfileMenu])

  const setContentBlockingSitePreference = useCallback(async (mode: 'pause' | 'resume') => {
    const api = getElectronAPI()
    const hostname = contentBlockingState?.hostname || ''
    if (!api?.browser?.contentBlocking?.setSitePreference || !hostname) return
    const result = await api.browser.contentBlocking.setSitePreference(profileName, hostname, mode)
    if (result?.success) {
      await loadContentBlockingState(browserState.url)
    }
  }, [browserState.url, contentBlockingState?.hostname, loadContentBlockingState, profileName])

  const runPrimaryContentBlockingAction = useCallback(async () => {
    if (incognito || !contentBlockingState) return

    if (!contentBlockingState.effectiveEnabled) {
      const enabled = await ensureContentBlockingEnabled(browserState.url)
      await loadContentBlockingState(browserState.url)
      if (enabled && browserState.url.trim() && !isKaitBrowserHomeUrl(browserState.url)) {
        reload()
      }
      return
    }

    await setContentBlockingSitePreference(contentBlockingState.pausedForSite ? 'resume' : 'pause')
  }, [
    browserState.url,
    contentBlockingState,
    ensureContentBlockingEnabled,
    incognito,
    loadContentBlockingState,
    reload,
    setContentBlockingSitePreference,
  ])

  const closeToolbarMenus = useCallback(() => {
    setShowProfileMenu(false)
    setShowTranslationMenu(false)
    setShowContentBlockingMenu(false)
    setShowExtensionsMenu(false)
    setShowScreenshotMenu(false)
  }, [])

  const copyFullScreenshotToClipboard = useCallback(async () => {
    const api = getElectronAPI()
    if (!api?.aiBrowser?.copyScreenshotToClipboard || !bridgeViewportId) {
      showCaptureFeedback('Screenshot clipboard is unavailable')
      return
    }

    closeToolbarMenus()
    setAiActivityLabel('Copying screenshot')
    showCaptureFeedback('Copying screenshot…', 0)
    try {
      const result = await api.aiBrowser.copyScreenshotToClipboard(bridgeViewportId)
      if (result?.success === true) {
        setAiActivityLabel('Screenshot copied')
        showCaptureFeedback('Screenshot copied to clipboard')
      } else {
        const message = String(result?.error || 'Screenshot copy failed')
        setAiActivityLabel('Screenshot failed')
        showCaptureFeedback(message)
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error || 'Screenshot copy failed')
      setAiActivityLabel('Screenshot failed')
      showCaptureFeedback(message)
    } finally {
      scheduleAIActivityReset()
    }
  }, [bridgeViewportId, closeToolbarMenus, scheduleAIActivityReset, showCaptureFeedback])

  const beginRegionCapture = useCallback(() => {
    const api = getElectronAPI()
    if (!api?.aiBrowser?.captureRegionToClipboard || !bridgeViewportId) {
      showCaptureFeedback('Region capture is unavailable')
      return
    }
    closeToolbarMenus()
    setRegionCapture({
      active: true,
      dragging: false,
      startX: 0,
      startY: 0,
      currentX: 0,
      currentY: 0,
    })
    setAiActivityLabel('Selecting capture area')
    showCaptureFeedback('Drag to select a browser area', 0)
  }, [bridgeViewportId, closeToolbarMenus, showCaptureFeedback])

  const cancelRegionCapture = useCallback(() => {
    setRegionCapture(null)
    setAiActivityLabel(null)
    showCaptureFeedback('Region capture cancelled')
  }, [showCaptureFeedback])

  const readRegionCapturePoint = useCallback((event: ReactMouseEvent<HTMLElement>): { x: number; y: number } => {
    const targetRect = webviewHostRef.current?.getBoundingClientRect?.() || event.currentTarget.getBoundingClientRect()
    const left = Number(targetRect?.left) || 0
    const top = Number(targetRect?.top) || 0
    const width = Number(targetRect?.width) || 0
    const height = Number(targetRect?.height) || 0
    const rawX = event.clientX - left
    const rawY = event.clientY - top
    return {
      x: width > 0 ? Math.max(0, Math.min(width, rawX)) : Math.max(0, rawX),
      y: height > 0 ? Math.max(0, Math.min(height, rawY)) : Math.max(0, rawY),
    }
  }, [])

  const handleRegionCaptureMouseDown = useCallback((event: ReactMouseEvent<HTMLDivElement>) => {
    if (!regionCapture) return
    event.preventDefault()
    event.stopPropagation()
    const point = readRegionCapturePoint(event)
    setRegionCapture({
      active: true,
      dragging: true,
      startX: point.x,
      startY: point.y,
      currentX: point.x,
      currentY: point.y,
    })
  }, [readRegionCapturePoint, regionCapture])

  const handleRegionCaptureMouseMove = useCallback((event: ReactMouseEvent<HTMLDivElement>) => {
    if (!regionCapture?.dragging) return
    event.preventDefault()
    event.stopPropagation()
    const point = readRegionCapturePoint(event)
    setRegionCapture((current) => current
      ? { ...current, currentX: point.x, currentY: point.y }
      : current
    )
  }, [readRegionCapturePoint, regionCapture?.dragging])

  const handleRegionCaptureMouseUp = useCallback(async (event: ReactMouseEvent<HTMLDivElement>) => {
    if (!regionCapture?.dragging) return
    event.preventDefault()
    event.stopPropagation()
    const point = readRegionCapturePoint(event)
    const completedState = { ...regionCapture, dragging: false, currentX: point.x, currentY: point.y }
    const region = resolveBrowserCaptureSelectionRect(completedState)
    if (!region || region.width < 4 || region.height < 4) {
      setRegionCapture(null)
      setAiActivityLabel(null)
      showCaptureFeedback('Select a larger area')
      return
    }

    const api = getElectronAPI()
    if (!api?.aiBrowser?.captureRegionToClipboard || !bridgeViewportId) {
      setRegionCapture(null)
      setAiActivityLabel(null)
      showCaptureFeedback('Region capture is unavailable')
      return
    }

    setRegionCapture(null)
    setAiActivityLabel('Copying selected area')
    showCaptureFeedback('Copying selected area…', 0)
    try {
      const result = await api.aiBrowser.captureRegionToClipboard(bridgeViewportId, region)
      if (result?.success === true) {
        setAiActivityLabel('Area copied')
        showCaptureFeedback('Selected area copied to clipboard')
      } else {
        const message = String(result?.error || 'Region capture failed')
        setAiActivityLabel('Area capture failed')
        showCaptureFeedback(message)
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error || 'Region capture failed')
      setAiActivityLabel('Area capture failed')
      showCaptureFeedback(message)
    } finally {
      scheduleAIActivityReset()
    }
  }, [bridgeViewportId, readRegionCapturePoint, regionCapture, scheduleAIActivityReset, showCaptureFeedback])

  // Profile management
  const clearSession = useCallback(async () => {
    const api = getElectronAPI()
    if (!api) return

    if (confirm('Clear all saved login data for this profile?')) {
      const result = await api.browser.clearSession(profileName)
      if (result.success) {
        // Reload page after clearing
        webviewRef.current?.reload()
      }
      setShowProfileMenu(false)
    }
  }, [profileName, setShowProfileMenu])

  const toggleIncognito = useCallback(async () => {
    if (incognito) {
      if (!confirm('Switch to Regular Mode?\n\nThis will restart the browser and enable cookie/history saving for profile "' + profileName + '".')) {
        return
      }
    }
    // Switching modes will trigger useEffect to update partition
    setIncognito(!incognito)
  }, [incognito, profileName, setIncognito])

  // Not in Electron
  if (!isElectron()) {
    return (
      <div className="h-full flex flex-col items-center justify-center p-8 text-ide-muted" style={{ backgroundColor: 'var(--viewport-surface)' }}>
        <div className="text-lg mb-2">Electron Required</div>
        <div className="text-sm text-center">
          Native browser embedding requires Electron environment.
          <br />
          Please use KAIT Desktop for this feature.
        </div>
      </div>
    )
  }

  // Waiting for partition
  if (!partition) {
    return (
      <div className="h-full flex flex-col items-center justify-center text-ide-muted" style={{ backgroundColor: 'var(--viewport-surface)' }}>
        <Loader2 className="w-8 h-8 animate-spin mb-3" />
        <div>Initializing browser session...</div>
      </div>
    )
  }

  const { url, title, canGoBack, canGoForward, isLoading, isSecure } = browserState
  const showKaitBrowserHome = !incognito && isKaitBrowserHomeUrl(url)
    && (!hasTargetBridge || Boolean(retainedTabs.activeSlotId))
  // Any Studio-owned page paints over the guest, so the guest must yield input and paint.
  const internalPageVisible = showKaitBrowserHome || showBrowserSettingsPage
  const regionSelectionRect = resolveBrowserCaptureSelectionRect(regionCapture)

  return (
    <div
      className="browser-viewport-shell h-full flex flex-col"
      data-browser-incognito={incognito ? 'true' : undefined}
      data-viewport-id={bindingViewportId || undefined}
      data-viewport-type="browser"
      data-url={url || ''}
      data-title={title || ''}
      data-browser-presentation={presentation?.immersive ? 'immersive' : 'standard'}
    >
      {/* Browser toolbar */}
      <div
        className={`browser-toolbar flex items-center gap-2 px-2.5 py-2 ${incognito ? 'browser-toolbar--incognito' : ''}`}
      >
        <div
          className="browser-chrome-control-group flex shrink-0 items-center gap-0.5 rounded-full p-0.5"
        >
          <button
            onClick={goBack}
            disabled={!canGoBack}
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-ide-muted transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:text-ide-text active:scale-[0.97] disabled:cursor-not-allowed disabled:opacity-30"
            title="Back"
          >
            <ArrowLeft size={15} />
          </button>

          <button
            onClick={goForward}
            disabled={!canGoForward}
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-ide-muted transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:text-ide-text active:scale-[0.97] disabled:cursor-not-allowed disabled:opacity-30"
            title="Forward"
          >
            <ArrowRight size={15} />
          </button>

          <button
            onClick={reload}
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-ide-muted transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:text-ide-text active:scale-[0.97]"
            title="Reload"
          >
            {isLoading ? (
              <Loader2 size={15} className="animate-spin" />
            ) : (
              <RotateCw size={15} />
            )}
          </button>

          <button
            onClick={goHome}
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-ide-muted transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:text-ide-text active:scale-[0.97]"
            title="Home"
          >
            <Home size={15} />
          </button>
        </div>

        {/* URL bar */}
        <form
          onSubmit={handleUrlSubmit}
          className="browser-url-bar flex h-9 min-w-[220px] flex-1 items-center gap-2 rounded-full px-2 py-1 transition-[background-color,box-shadow] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)]"
        >
          <span
            className={`browser-chrome-icon-well flex h-6 w-6 shrink-0 items-center justify-center rounded-full ${isSecure ? 'browser-chrome-icon-well--secure' : ''}`}
            title={isSecure ? 'Secure connection' : 'Not secure'}
          >
            {isSecure ? <Shield size={13} /> : <ShieldOff size={13} />}
          </span>
          <input
            type="text"
            value={urlInput}
            onChange={(e) => setUrlInput(e.target.value)}
            placeholder="Search or enter URL"
            className="min-w-0 flex-1 bg-transparent px-1 text-sm text-ide-text outline-none"
          />
          <button
            type="submit"
            className="browser-chrome-primary-button inline-flex h-7 shrink-0 items-center justify-center rounded-full px-3 text-xs font-medium transition-[filter,transform,background-color,color] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:brightness-105 active:scale-[0.97]"
          >
            Go
          </button>
        </form>

        {!presentation?.immersive && (
        <div
          className="browser-chrome-control-group flex shrink-0 items-center gap-1 rounded-full p-0.5"
        >
          <button
            onClick={toggleIncognito}
            className={`inline-flex h-8 w-8 items-center justify-center rounded-full transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.97] ${incognito
              ? 'browser-chrome-action--active'
              : 'text-ide-muted hover:bg-ide-hover/75 hover:text-ide-text'
              }`}
            title={incognito ? 'Incognito Mode (ON) - History not saved' : 'Regular Mode - Click to switch to Incognito'}
          >
            <VenetianMask
              size={15}
              className={incognito ? 'browser-chrome-action-icon--incognito-active' : 'browser-chrome-action-icon--incognito'}
            />
          </button>

          {/* Profile menu */}
          <div className="relative">
            <button
              onClick={() => {
                setShowProfileMenu((value) => !value)
                setShowTranslationMenu(false)
                setShowContentBlockingMenu(false)
                setShowExtensionsMenu(false)
                setShowScreenshotMenu(false)
              }}
              className={`browser-chrome-profile-trigger inline-flex h-8 max-w-[120px] items-center gap-1.5 rounded-full px-2.5 transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.97] ${showProfileMenu ? 'browser-chrome-profile-trigger--open' : ''}`}
              title={`Profile: ${accountProfile?.displayName || profileName}`}
            >
              {accountProfile?.avatarUrl ? (
                <img
                  src={accountProfile.avatarUrl}
                  alt=""
                  className="h-[18px] w-[18px] shrink-0 rounded-full object-cover"
                />
              ) : (
                <User size={15} className="browser-chrome-action-icon--profile" />
              )}
              <span className="truncate text-xs">{accountProfile?.displayName || profileName}</span>
            </button>

            {showProfileMenu && (
              <div
                className="browser-popover absolute right-0 top-full z-20 mt-2 w-[340px] max-w-[80vw] overflow-hidden rounded-2xl border p-1"
              >
                <div className="browser-popover__header rounded-xl px-3 py-3">
                  <div className="text-[10px] font-medium uppercase tracking-[0.14em] text-ide-muted">Profile</div>
                  <div className="mt-0.5 flex items-center gap-2 text-sm font-medium text-ide-text">
                    {accountProfile?.avatarUrl ? (
                      <img
                        src={accountProfile.avatarUrl}
                        alt=""
                        className="h-5 w-5 shrink-0 rounded-full object-cover"
                      />
                    ) : (
                      <span className="browser-status-dot browser-status-dot--info h-2 w-2 rounded-full" />
                    )}
                    <span className="truncate">{accountProfile?.displayName || profileName}</span>
                  </div>
                  {accountProfile?.displayName && (
                    <div className="mt-1 truncate text-[11px] text-ide-muted">{profileName}</div>
                  )}
                </div>
                <div className="browser-status-badge browser-status-badge--success mx-1 mt-1 rounded-xl px-3 py-2 text-xs">
                  <Save size={12} className="mr-1 inline" />
                  Login auto-saved
                </div>
                <div className="px-1 pb-1">
                  <button
                    type="button"
                    onClick={() => {
                      setShowProfileMenu(false)
                      setShowBrowserSettingsPage(true)
                    }}
                    className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-sm text-ide-text transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.99]"
                    data-testid="browser-open-settings-page"
                  >
                    <Settings size={14} />
                    설정
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setShowProfileMenu(false)
                      setShowBrowserSettings(true)
                    }}
                    className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-sm text-ide-text transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.99]"
                    data-testid="browser-open-settings"
                  >
                    <History size={14} />
                    간편 설정
                  </button>
                  <button
                    onClick={clearSession}
                    className="browser-chrome-menu-danger flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-sm transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.99]"
                  >
                    <Trash2 size={14} />
                    Clear Login State
                  </button>
                </div>
              </div>
            )}
          </div>


          <div className="relative">
            <button
              type="button"
              onClick={() => {
                setShowScreenshotMenu((value) => !value)
                setShowExtensionsMenu(false)
                setShowContentBlockingMenu(false)
                setShowTranslationMenu(false)
                setShowProfileMenu(false)
              }}
              className={`inline-flex h-8 w-8 items-center justify-center rounded-full transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.97] ${showScreenshotMenu || regionCapture ? 'browser-chrome-action--active' : 'text-ide-muted hover:bg-ide-hover/75 hover:text-ide-text'}`}
              title="Screenshot and capture"
              aria-label="Screenshot actions"
              aria-expanded={showScreenshotMenu}
              data-testid="browser-screenshot-menu-button"
            >
              <Camera
                size={15}
                className={showScreenshotMenu || regionCapture ? 'browser-chrome-action-icon--capture-active' : 'browser-chrome-action-icon--capture'}
              />
            </button>
            {showScreenshotMenu && (
              <div
                className="browser-popover absolute right-0 top-full z-20 mt-2 w-[286px] overflow-hidden rounded-2xl border p-1"
              >
                <div className="browser-popover__header rounded-xl px-3 py-3">
                  <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
                    <span className="browser-popover__icon browser-popover__icon--accent flex h-7 w-7 items-center justify-center rounded-full border">
                      <Camera size={14} />
                    </span>
                    <span>Screenshot</span>
                  </div>
                  <div className="mt-1 text-[11px] leading-4 text-ide-muted">Copy the full browser image or drag-select part of the page.</div>
                </div>
                <div className="space-y-1 p-2">
                  <button
                    type="button"
                    onClick={() => void copyFullScreenshotToClipboard()}
                    className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-sm text-ide-text transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.99]"
                    data-testid="browser-copy-screenshot-button"
                  >
                    <ClipboardCheck size={14} className="browser-chrome-icon-inline--success" />
                    Copy full screenshot
                  </button>
                  <button
                    type="button"
                    onClick={beginRegionCapture}
                    className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-sm text-ide-text transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.99]"
                    data-testid="browser-start-region-capture-button"
                  >
                    <Crop size={14} className="browser-chrome-icon-inline--neutral" />
                    Select area to copy
                  </button>
                </div>
              </div>
            )}
          </div>

          <BrowserPinnedExtensionIcons
            items={storeExtensions.items}
            onOpenPopup={openStoreExtensionPopup}
          />

          <div className="relative">
            <button
              onClick={() => {
                setShowExtensionsMenu((value) => !value)
                setShowContentBlockingMenu(false)
                setShowTranslationMenu(false)
                setShowProfileMenu(false)
                setShowScreenshotMenu(false)
                setShowSecureNetworkMenu(false)
              }}
              className={`inline-flex h-8 w-8 items-center justify-center rounded-full transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.97] ${showExtensionsMenu ? 'browser-chrome-action--active' : 'text-ide-muted hover:bg-ide-hover/75 hover:text-ide-text'}`}
              title={t('browserExtensions.popover.title')}
              aria-label={t('browserExtensions.popover.title')}
              aria-expanded={showExtensionsMenu}
            >
              <Puzzle
                size={15}
                className={showExtensionsMenu ? 'browser-chrome-action-icon--extensions-active' : 'browser-chrome-action-icon--extensions'}
              />
            </button>
            {showExtensionsMenu && (
              <div className="browser-popover browser-extension-popover absolute right-0 top-full z-20 mt-2 w-[380px] max-w-[86vw] overflow-hidden rounded-2xl border p-1">
                <div className="browser-popover__header rounded-xl px-3 py-3">
                  <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
                    <span className="browser-popover__icon flex h-7 w-7 items-center justify-center rounded-full border text-ide-text">
                      <Puzzle size={14} />
                    </span>
                    <span>{t('browserExtensions.popover.title')}</span>
                  </div>
                  <div className="mt-1 text-[11px] leading-4 text-ide-muted">{t('browserExtensions.popover.description')}</div>
                </div>
                <BrowserStoreExtensionsPanel
                  profileName={profileName}
                  incognito={incognito}
                  items={storeExtensions.items}
                  isLoading={storeExtensions.isLoading}
                  error={storeExtensions.error}
                  runtimeReady={storeExtensions.runtimeReady}
                  onReload={storeExtensions.reload}
                  onPatchItem={storeExtensions.patchItem}
                  onOpenUrl={navigate}
                  onOpenPopup={openStoreExtensionPopup}
                />
                <div className="browser-popover__divider mx-2 my-2" />
                <BrowserExtensionRegistryPanel
                  profileName={profileName}
                  incognito={incognito}
                />
              </div>
            )}
          </div>

          <div className="relative">
            <button
              onClick={() => {
                setShowContentBlockingMenu((value) => !value)
                setShowTranslationMenu(false)
                setShowProfileMenu(false)
                setShowExtensionsMenu(false)
                setShowSecureNetworkMenu(false)
              }}
              className={`inline-flex h-8 w-8 items-center justify-center rounded-full transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.97] ${contentBlockingState?.activeOnSite ? 'browser-chrome-action--success' : 'browser-chrome-action--muted'} ${contentBlockingState?.effectiveEnabled ? '' : 'opacity-70'}`}
              title={contentBlockingState?.reason || 'Content blocking options'}
            >
              <Ban
                size={15}
                className={contentBlockingState?.activeOnSite
                  ? 'browser-chrome-action-icon--blocking-active'
                  : contentBlockingState?.effectiveEnabled
                    ? 'browser-chrome-action-icon--blocking-ready'
                    : 'browser-chrome-action-icon--blocking-disabled'}
              />
            </button>
            {contentBlockingState?.activeOnSite && (
              <span
                className="browser-chrome-count-badge pointer-events-none absolute -right-0.5 -top-0.5 h-2.5 min-w-[10px] rounded-full border px-[2px] text-[8px] leading-[10px]"
              >
                {Math.min(contentBlockingState.siteBlockedRequestCount, 99)}
              </span>
            )}
            {showContentBlockingMenu && (
              <div
                className="browser-popover absolute right-0 top-full z-20 mt-2 w-[276px] overflow-hidden rounded-2xl border p-1"
              >
                <div className="rounded-xl px-3 py-3" style={{ backgroundColor: 'color-mix(in srgb, var(--viewport-muted-surface) 56%, transparent)' }}>
                  <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
                    <span className="browser-popover__icon browser-popover__icon--success flex h-7 w-7 items-center justify-center rounded-full border">
                      <Ban size={14} />
                    </span>
                    <span>Content Blocking</span>
                    {contentBlockingState?.activeOnSite && (
                      <span className="browser-status-badge browser-status-badge--success rounded-full border px-2 py-0.5 text-[10px]">
                        active
                      </span>
                    )}
                  </div>
                  <div className="mt-1 text-[11px] leading-4 text-ide-muted">{contentBlockingState?.reason || 'Manage blocking for this site.'}</div>
                </div>
                <div className="p-2">
                  <button
                    type="button"
                    onClick={() => void runPrimaryContentBlockingAction()}
                    disabled={!contentBlockingState || (contentBlockingState.effectiveEnabled && !contentBlockingState.hostname)}
                    className="browser-chrome-primary-button browser-chrome-primary-button--success w-full rounded-full border px-3 py-1.5 text-sm transition-[filter,transform,background-color,border-color,color] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:brightness-105 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {!contentBlockingState?.effectiveEnabled
                      ? 'Enable content blocking'
                      : contentBlockingState?.pausedForSite
                        ? 'Resume blocking on this site'
                        : 'Pause blocking on this site'}
                  </button>
                </div>
                <div className="space-y-1 px-3 pb-3 text-xs text-ide-muted">
                  {contentBlockingState?.hostname && <div>Site: {contentBlockingState.hostname}</div>}
                  <div>Blocked requests on this site: {contentBlockingState?.siteBlockedRequestCount || 0}</div>
                </div>
              </div>
            )}
          </div>

          <div className="relative">
            <button
              onClick={() => {
                setShowSecureNetworkMenu((value) => !value)
                setShowContentBlockingMenu(false)
                setShowTranslationMenu(false)
                setShowProfileMenu(false)
                setShowExtensionsMenu(false)
                setShowScreenshotMenu(false)
              }}
              className={`inline-flex h-8 w-8 items-center justify-center rounded-full transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.97] ${showSecureNetworkMenu ? 'browser-chrome-action--active' : 'text-ide-muted hover:bg-ide-hover/75 hover:text-ide-text'}`}
              title="Secure Network"
              aria-label="Secure Network"
              aria-expanded={showSecureNetworkMenu}
              data-testid="browser-secure-network-button"
            >
              <Shield size={15} />
            </button>
            {showSecureNetworkMenu && (
              <BrowserSecureNetworkPanel
                profileName={profileName}
                incognito={incognito}
                currentUrl={browserState.url}
                onClose={() => setShowSecureNetworkMenu(false)}
              />
            )}
          </div>

          <div className="relative">
            <button
              onClick={() => {
                setShowTranslationMenu((value) => !value)
                setShowContentBlockingMenu(false)
                setShowProfileMenu(false)
                setShowExtensionsMenu(false)
                setShowSecureNetworkMenu(false)
              }}
              className={`inline-flex h-8 w-8 items-center justify-center rounded-full transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] active:scale-[0.97] ${translationState?.translated ? 'browser-chrome-action--active' : 'browser-chrome-action--muted'} ${translationState?.effectiveEnabled ? '' : 'opacity-70'}`}
              title={translationState?.translated
                ? 'Translation options (translated page)'
                : translationState?.effectiveEnabled
                  ? `Translation options (${translationState?.targetLanguage || 'ko'})`
                  : translationState?.reason || 'Page translation is disabled for this profile.'}
            >
              <Languages
                size={15}
                className={translationState?.translated
                  ? 'browser-chrome-action-icon--translation-active'
                  : translationState?.effectiveEnabled
                    ? 'browser-chrome-action-icon--translation-ready'
                    : 'browser-chrome-action-icon--translation-disabled'}
              />
            </button>
            {translationState?.translated && (
              <span
                className="pointer-events-none absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full border"
                style={{ backgroundColor: 'var(--accent-primary)', borderColor: 'var(--viewport-chrome)' }}
              />
            )}
            {showTranslationMenu && (
              <div
                className="browser-popover absolute right-0 top-full z-20 mt-2 w-[276px] overflow-hidden rounded-2xl border p-1"
              >
                <div className="rounded-xl px-3 py-3" style={{ backgroundColor: 'color-mix(in srgb, var(--viewport-muted-surface) 56%, transparent)' }}>
                  <div className="flex items-center gap-2 text-sm font-medium text-ide-text">
                    <span className="browser-popover__icon browser-popover__icon--accent flex h-7 w-7 items-center justify-center rounded-full border">
                      <Languages size={14} />
                    </span>
                    <span>Page Translation</span>
                    {translationState?.translated && (
                      <span className="browser-status-badge browser-status-badge--accent rounded-full border px-2 py-0.5 text-[10px]">
                        Translated
                      </span>
                    )}
                  </div>
                  <div className="mt-1 text-[11px] leading-4 text-ide-muted">{translationState?.reason || 'Manage translation for this page.'}</div>
                </div>
                <div className="p-2">
                  <button
                    type="button"
                    onClick={() => void runPrimaryTranslationAction()}
                    disabled={incognito || !translationState || translationState.neverTranslate || (!translationState.canRestore && !translationState.canTranslate)}
                    className="browser-chrome-primary-button w-full rounded-full border px-3 py-1.5 text-sm transition-[filter,transform,background-color,border-color,color] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:brightness-105 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {translationState?.canRestore ? 'Show original page' : `Translate this page to ${translationState?.targetLanguage || 'ko'}`}
                  </button>
                </div>
                <div className="space-y-2 px-2 pb-2">
                  <button
                    type="button"
                    onClick={() => void setSiteTranslationPreference(translationState?.alwaysTranslate ? 'default' : 'always')}
                    disabled={!translationState?.hostname}
                    className={`w-full rounded-xl border px-2.5 py-1.5 text-left text-xs transition-[background-color,border-color,color] duration-150 ${translationState?.alwaysTranslate ? 'browser-chrome-preference--active' : 'text-ide-text hover:bg-ide-hover/70'} disabled:cursor-not-allowed disabled:opacity-50`}
                    style={{ borderColor: 'color-mix(in srgb, var(--viewport-divider) 64%, transparent)' }}
                  >
                    {translationState?.alwaysTranslate ? 'Always translate this site: ON' : 'Always translate this site'}
                  </button>
                  <button
                    type="button"
                    onClick={() => void setSiteTranslationPreference(translationState?.neverTranslate ? 'default' : 'never')}
                    disabled={!translationState?.hostname}
                    className={`w-full rounded-xl border px-2.5 py-1.5 text-left text-xs transition-[background-color,border-color,color] duration-150 ${translationState?.neverTranslate ? 'browser-chrome-preference--danger' : 'text-ide-text hover:bg-ide-hover/70'} disabled:cursor-not-allowed disabled:opacity-50`}
                    style={{ borderColor: 'color-mix(in srgb, var(--viewport-divider) 64%, transparent)' }}
                  >
                    {translationState?.neverTranslate ? 'Never translate this site: ON' : 'Never translate this site'}
                  </button>
                  {translationState?.hostname && (
                    <div className="px-1 text-[11px] text-ide-muted">Site: {translationState.hostname}</div>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* External link */}
          {url && !showKaitBrowserHome && (
            <a
              href={url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex h-8 w-8 items-center justify-center rounded-full text-ide-muted transition-[background-color,color,transform] duration-150 ease-[cubic-bezier(0.23,1,0.32,1)] hover:text-ide-text active:scale-[0.97]"
              title="Open in system browser"
            >
              <ExternalLink size={15} />
            </a>
          )}
        </div>
        )}
      </div>

      {!presentation?.immersive && (
        <BrowserBookmarkBar
          profileName={profileName}
          incognito={incognito}
          currentUrl={url}
          currentTitle={title}
          currentFaviconUrl={browserState.faviconUrl}
          onNavigate={navigate}
        />
      )}

      {hasTargetBridge && (
        <BrowserTabStrip
          tabs={retainedTabs.tabs}
          activeSlotId={retainedTabs.activeSlotId}
          backgroundActivitySlotId={backgroundActivitySlotId}
          onSelect={retainedTabs.selectTab}
          onClose={retainedTabs.closeTab}
          onNew={retainedTabs.newTab}
        />
      )}

      {/* Palette perimeter owns the inset; the measured host remains the exact guest rectangle. */}
      <div className="browser-page-frame flex flex-1 min-h-0 min-w-0" data-testid="browser-page-frame">
        <div ref={webviewHostRef} className="browser-webview-host flex-1 min-h-0 min-w-0 overflow-hidden relative" data-testid="browser-webview-host" onClick={() => {
        setShowProfileMenu(false)
        setShowTranslationMenu(false)
        setShowContentBlockingMenu(false)
        setShowExtensionsMenu(false)
        setShowScreenshotMenu(false)
      }}>
        {partition && (incognito || webviewSrc) && (hasTargetBridge ? retainedTabs.tabs : [{ slotId: 'initial', src: webviewSrc, title: '' }]).map(tab => (
          <webview
            key={`${partition}:${tab.slotId}`}
            ref={hasTargetBridge ? (node: any) => retainedTabs.registerNode(tab.slotId, node) : bindWebviewRef}
            src={tab.slotId === 'initial' ? (incognito ? `data:text/html;charset=utf-8,${encodeURIComponent(INCOGNITO_HTML)}` : webviewSrc) : tab.src}
            partition={partition}
            style={{
              width: '100%',
              height: '100%',
              display: 'flex',
              position: 'absolute', inset: 0,
              zIndex: !hasTargetBridge || retainedTabs.activeSlotId === tab.slotId ? 1 : 0,
              // Keep the blank guest mounted/registered, but let Studio's internal page own paint and input.
              pointerEvents: !internalPageVisible && (!hasTargetBridge || retainedTabs.activeSlotId === tab.slotId) ? 'auto' : 'none',
              opacity: !internalPageVisible && (!hasTargetBridge || retainedTabs.activeSlotId === tab.slotId) ? 1 : 0,
              backgroundColor: WEBVIEW_GUEST_SURFACE_BACKGROUND,
              colorScheme: WEBVIEW_GUEST_SURFACE_COLOR_SCHEME,
            }}
            preload={translationGuestPreloadPath || undefined}
            // @ts-expect-error - webview attributes not in React types
            allowpopups="true"
            // AI-controlled browser guests must keep rendering independently from
            // the human-selected Studio tab. Desktop registerHost applies the same
            // policy to the resolved guest WebContents as a runtime backstop.
            webpreferences="contextIsolation=no, nodeIntegration=no, backgroundThrottling=no"
          />
        ))}
        {showKaitBrowserHome && !showBrowserSettingsPage && (
          <KaitBrowserStartPage
            profileName={profileName}
            incognito={incognito}
            onNavigate={navigate}
          />
        )}
        {showBrowserSettingsPage && (
          <BrowserSettingsPage
            profileName={profileName}
            incognito={incognito}
            onClose={() => setShowBrowserSettingsPage(false)}
            // Following a link from settings must leave settings, or the destination
            // loads underneath an overlay that still covers the guest.
            onNavigate={navigateFromSettingsPage}
            onOpenExtensionPopup={openStoreExtensionPopup}
          />
        )}
        {regionCapture && (
          <div
            data-testid="browser-region-capture-overlay"
            className="browser-region-capture-overlay absolute inset-0 z-30 cursor-crosshair select-none"
            onMouseDown={handleRegionCaptureMouseDown}
            onMouseMove={handleRegionCaptureMouseMove}
            onMouseUp={(event) => { void handleRegionCaptureMouseUp(event) }}
            onClick={(event) => event.stopPropagation()}
          >
            <div className="browser-region-capture-instruction pointer-events-none absolute left-1/2 top-4 -translate-x-1/2 rounded-full border px-3 py-1.5 text-xs font-medium">
              Drag to select a capture area · Esc to cancel
            </div>
            <button
              type="button"
              className="browser-region-capture-cancel absolute right-3 top-3 inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs transition"
              onMouseDown={(event) => event.stopPropagation()}
              onClick={(event) => {
                event.stopPropagation()
                cancelRegionCapture()
              }}
            >
              <X size={12} />
              Cancel
            </button>
            {regionSelectionRect && (
              <div
                data-testid="browser-region-capture-selection"
                className="browser-region-capture-selection absolute rounded-lg border-2"
                style={{
                  left: regionSelectionRect.x,
                  top: regionSelectionRect.y,
                  width: regionSelectionRect.width,
                  height: regionSelectionRect.height,
                }}
              />
            )}
          </div>
        )}
        <BrowserControlOverlayRuntime
          scopeKey={controlPresenceScopeKey}
          controlSessionId={controlSessionId}
          ownerProfileId={ownerProfileId}
          boundAiId={boundAiId}
          aiInstances={aiInstances}
          isActive={isActive}
        />
        <BrowserBindingBubble
          key={bindingRequest?.id || 'binding-idle'}
          request={bindingRequest?.detail || null}
          viewportId={bindingViewportId || ''}
          currentUrl={url}
          resolveRuntimeContext={resolveBindingRuntimeContext}
          resolveContextImage={resolveBindingContextImage}
          onClose={closeBindingBubble}
          onApply={applyBindingPayload}
        />
        {captureFeedback && (
          <div
            data-testid="browser-capture-feedback"
            className="browser-capture-toast pointer-events-none absolute bottom-3 left-1/2 z-40 -translate-x-1/2"
          >
            <span
              className="browser-status-badge browser-status-badge--info inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium"
              style={{
                backgroundColor: 'color-mix(in srgb, var(--viewport-statusbar-bg) 92%, transparent)',
                color: 'var(--viewport-statusbar-fg)',
              }}
            >
              <ClipboardCheck size={12} />
              {captureFeedback}
            </span>
          </div>
        )}
        </div>
        <BrowserSettingsModal
          open={showBrowserSettings}
          profileName={profileName}
          onClose={() => setShowBrowserSettings(false)}
        />
      </div>
    </div>
  )
}

export default memo(ChromiumBrowserRenderer)
