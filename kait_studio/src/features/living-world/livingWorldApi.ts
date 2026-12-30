import { consumeSSEStream } from './runtime/sse'
import type { SSEEvent } from './runtime/sse'
import { buildStudioRequestAnalytics, mergeRequestAnalyticsMetadata } from '../../api/requestAnalytics'

export interface PixelAIInstance {
  ai_instance_id: string
  name: string
  description?: string | null
  profile_image_url?: string | null
  category?: string | null
  tags?: string[] | null
}

export interface SimulatorZone {
  id: string
  label: string
  x: number
  y: number
  w: number
  h: number
  floor: string
}

export interface SimulatorWall {
  id: string
  x: number
  y: number
  w: number
  h: number
}

export interface SimulatorFurniture {
  id: string
  kind: string
  label: string
  zone_id: string
  x: number
  y: number
  w: number
  h: number
  is_occupiable: boolean
  has_menu: boolean
  interaction: string
  facing?: string
  depth?: number
}

export interface SimulatorSpawnPoint {
  x: number
  y: number
  zone_id?: string
}

export interface SimulatorMapManifest {
  version: string
  tile_size: number
  dimensions: {
    width: number
    height: number
  }
  zones: SimulatorZone[]
  walls: SimulatorWall[]
  furniture: SimulatorFurniture[]
  spawn_points: {
    ai: SimulatorSpawnPoint[]
    player: SimulatorSpawnPoint[]
  }
}

export const EMPTY_SIMULATOR_MAP_MANIFEST: SimulatorMapManifest = {
  version: 'fallback-empty',
  tile_size: 24,
  dimensions: { width: 30, height: 18 },
  zones: [
    {
      id: 'fallback',
      label: 'Fallback',
      x: 1,
      y: 1,
      w: 28,
      h: 16,
      floor: 'slate',
    },
  ],
  walls: [
    { id: 'top', x: 0, y: 0, w: 30, h: 1 },
    { id: 'bottom', x: 0, y: 17, w: 30, h: 1 },
    { id: 'left', x: 0, y: 0, w: 1, h: 18 },
    { id: 'right', x: 29, y: 0, w: 1, h: 18 },
  ],
  furniture: [],
  spawn_points: {
    ai: [{ x: 8, y: 8, zone_id: 'fallback' }],
    player: [{ x: 4, y: 14, zone_id: 'fallback' }],
  },
}

const TERMINAL_EVENTS = new Set([
  'pipeline_end',
  'pipeline_complete',
  'execution_complete',
  'execution_error',
  'execution_timeout',
  'pipeline_interrupted',
  'error',
])

function trimTrailingSlash(value: string): string {
  return value.replace(/\/+$/, '')
}

function resolveApiRoot(): string {
  const configuredApiUrl = String(import.meta.env.VITE_API_URL || '').trim()
  return configuredApiUrl ? `${trimTrailingSlash(configuredApiUrl)}/api/v1` : '/api/v1'
}

const API_ROOT = resolveApiRoot()

function resolveErrorMessage(payload: unknown, fallback: string): string {
  if (!payload || typeof payload !== 'object') return fallback
  const detail = (payload as Record<string, unknown>).detail
  if (typeof detail === 'string' && detail.trim()) return detail
  return fallback
}

async function parseErrorResponse(response: Response, fallback: string): Promise<string> {
  try {
    const payload = await response.json()
    return resolveErrorMessage(payload, fallback)
  } catch {
    return fallback
  }
}

async function fetchWithToken(
  path: string,
  token: string,
  init: RequestInit = {}
): Promise<Response> {
  const headers = new Headers(init.headers || {})
  headers.set('Authorization', `Bearer ${token}`)
  return fetch(`${API_ROOT}${path}`, {
    ...init,
    headers,
  })
}

export async function loginWithAccount(email: string, password: string): Promise<string> {
  const body = new URLSearchParams()
  body.set('username', email)
  body.set('password', password)

  const response = await fetch(`${API_ROOT}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: body.toString(),
  })

  if (!response.ok) {
    throw new Error(await parseErrorResponse(response, '로그인에 실패했습니다.'))
  }

  const payload = await response.json() as { access_token?: string | null }
  const token = String(payload.access_token || '').trim()
  if (!token) {
    throw new Error('로그인은 성공했지만 access_token이 비어 있습니다.')
  }

  return token
}

export async function fetchAccessibleAIInstances(token: string): Promise<PixelAIInstance[]> {
  const response = await fetchWithToken('/conversation/ai-instances', token, {
    method: 'GET',
  })
  if (!response.ok) {
    throw new Error(await parseErrorResponse(response, 'AI 목록을 불러오지 못했습니다.'))
  }
  const payload = await response.json()
  if (!Array.isArray(payload)) return []
  return payload as PixelAIInstance[]
}

function isValidManifest(payload: unknown): payload is SimulatorMapManifest {
  if (!payload || typeof payload !== 'object') return false
  const record = payload as Record<string, unknown>
  const dimensions = record.dimensions
  const spawnPoints = record.spawn_points
  return (
    typeof record.version === 'string'
    && typeof record.tile_size === 'number'
    && dimensions !== null
    && typeof dimensions === 'object'
    && typeof (dimensions as Record<string, unknown>).width === 'number'
    && typeof (dimensions as Record<string, unknown>).height === 'number'
    && Array.isArray(record.zones)
    && Array.isArray(record.walls)
    && Array.isArray(record.furniture)
    && spawnPoints !== null
    && typeof spawnPoints === 'object'
    && Array.isArray((spawnPoints as Record<string, unknown>).ai)
    && Array.isArray((spawnPoints as Record<string, unknown>).player)
  )
}

export async function fetchSimulatorMapManifest(): Promise<SimulatorMapManifest> {
  const response = await fetch(`${API_ROOT}/system/simulator/map-manifest`, {
    method: 'GET',
  })
  if (!response.ok) {
    throw new Error(await parseErrorResponse(response, '시뮬레이터 맵 계약을 불러오지 못했습니다.'))
  }
  const payload = await response.json()
  if (!isValidManifest(payload)) {
    throw new Error('시뮬레이터 맵 계약 형식이 올바르지 않습니다.')
  }
  return payload
}

export interface StreamConversationOptions {
  token: string
  aiInstanceId: string
  sessionId: string
  userMessage: string
  metadata?: Record<string, unknown>
  signal?: AbortSignal
  onEvent: (event: SSEEvent) => void
}

export async function streamConversationTurn(options: StreamConversationOptions): Promise<void> {
  const requestMetadata = mergeRequestAnalyticsMetadata(
    options.metadata,
    buildStudioRequestAnalytics({ surface: 'living_world' })
  )
  const response = await fetchWithToken('/conversation/stream', options.token, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      ai_instance_id: options.aiInstanceId,
      session_id: options.sessionId,
      user_message: options.userMessage,
      input_type: 'text',
      metadata: requestMetadata,
    }),
    signal: options.signal,
  })

  if (!response.ok) {
    throw new Error(await parseErrorResponse(response, '대화 스트리밍 시작에 실패했습니다.'))
  }

  await consumeSSEStream(
    response,
    (event) => options.onEvent(event),
    {
      stopWhen: (event) => TERMINAL_EVENTS.has(event.event),
      onParseError: () => undefined,
    }
  )
}
