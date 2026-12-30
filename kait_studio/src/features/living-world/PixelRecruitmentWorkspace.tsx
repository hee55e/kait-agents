import type { CSSProperties, FormEvent } from 'react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { SSEEvent } from './runtime/sse'
import {
  EMPTY_SIMULATOR_MAP_MANIFEST,
  fetchAccessibleAIInstances,
  fetchSimulatorMapManifest,
  loginWithAccount,
  streamConversationTurn,
  type PixelAIInstance,
  type SimulatorFurniture,
  type SimulatorMapManifest,
  type SimulatorZone,
  type SimulatorWall,
} from './livingWorldApi'
import './styles/living_world.css'

type EntryMode = 'ai_token' | 'account'
type ActorKind = 'ai' | 'player'
type ActorDirection = 'north' | 'south' | 'east' | 'west'
type ActorMood = 'idle' | 'walking' | 'working' | 'resting' | 'meeting' | 'drinking' | 'chatting'
type TaskKind = 'work' | 'rest' | 'meeting' | 'drink' | 'library' | 'snack' | 'planning'

interface ActorNeeds {
  fatigue: number
  thirst: number
  focus: number
}

interface ActorPersona {
  hairStyle: 'short' | 'bob' | 'bun' | 'spike'
  hairColor: string
  outfitColor: string
  skinColor: string
}

interface ActorTarget {
  x: number
  y: number
}

interface OfficeActor {
  id: string
  kind: ActorKind
  name: string
  aiInstanceId: string | null
  category: string
  x: number
  y: number
  dir: ActorDirection
  mood: ActorMood
  needs: ActorNeeds
  persona: ActorPersona
  targetPoint: ActorTarget | null
  targetFurnitureId: string | null
  task: TaskKind | null
  taskUntil: number
  nextDecisionAt: number
  bubble: string
  bubbleUntil: number
  lockUntil: number
}

interface WorldEvent {
  id: string
  text: string
  ts: number
}

interface ChatEntry {
  id: string
  role: 'user' | 'assistant' | 'system'
  text: string
  streaming?: boolean
}

const TOKEN_EVENT_TYPES = new Set([
  'llm_token',
  'content_chunk',
  'content',
  'intermediate_token',
  'final_chunk',
])

const TERMINAL_TEXT_EVENT_TYPES = new Set([
  'pipeline_end',
  'pipeline_complete',
  'pipeline_interrupted',
  'execution_complete',
  'execution_error',
  'execution_timeout',
  'final_response',
  'cognitive_segments_update',
])

const SNAPSHOT_TEXT_EVENT_TYPES = new Set([
  'content',
  'content_chunk',
  'final_chunk',
  'pipeline_end',
  'pipeline_complete',
  'pipeline_interrupted',
  'execution_complete',
  'final_response',
  'cognitive_segments_update',
])

const CATEGORY_BASE_COLORS = ['#6ea8e7', '#84b38f', '#c28eb2', '#d9a47c', '#82bfc1', '#a8a0d1']
const HAIR_COLORS = ['#2a2d39', '#43372b', '#6b5b52', '#25364d', '#5f3d57']
const OUTFIT_COLORS = ['#6787a8', '#4f7d6d', '#7e6a92', '#8b6f58', '#5f7f84', '#6f6f9c']
const SKIN_COLORS = ['#d7b8a0', '#cfa78e', '#e0c1a5', '#b88d6f']
const STREAM_UI_FLUSH_MS = 48
const LEGACY_SIMULATION_TICK_MS = 170
const SIMULATION_TICK_MS = 33

interface FloorPalette {
  base: string
  accent: string
  line: string
}

function createId(prefix: string): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}_${crypto.randomUUID()}`
  }
  return `${prefix}_${Date.now()}_${Math.random().toString(16).slice(2)}`
}

function createSessionId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `session_${Date.now()}_${Math.random().toString(16).slice(2)}`
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

function hashString(value: string): number {
  let hash = 0
  for (let i = 0; i < value.length; i += 1) {
    hash = (hash * 31 + value.charCodeAt(i)) | 0
  }
  return Math.abs(hash)
}

function pickBySeed<T>(seed: number, values: T[]): T {
  return values[seed % values.length] || values[0]
}

function normalizeCategory(category: string | null | undefined): string {
  const text = String(category || '').trim()
  return text || '_uncategorized'
}

function formatCategory(category: string): string {
  if (category === '_uncategorized') return 'Uncategorized'
  return category
    .split('.')
    .map((part) => part.replace(/[_-]+/g, ' '))
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' / ')
}

function resolveDirection(dx: number, dy: number, fallback: ActorDirection): ActorDirection {
  if (Math.abs(dx) < 0.001 && Math.abs(dy) < 0.001) return fallback
  if (Math.abs(dx) > Math.abs(dy)) return dx > 0 ? 'east' : 'west'
  return dy > 0 ? 'south' : 'north'
}

function pointInRect(x: number, y: number, rect: { x: number; y: number; w: number; h: number }): boolean {
  return x >= rect.x && x < rect.x + rect.w && y >= rect.y && y < rect.y + rect.h
}

function distance(a: { x: number; y: number }, b: { x: number; y: number }): number {
  return Math.hypot(a.x - b.x, a.y - b.y)
}

function saturateNeed(value: number): number {
  return clamp(value, 0, 100)
}

function buildPersona(seedSource: string, category: string): ActorPersona {
  const seed = hashString(`${seedSource}:${category}`)
  return {
    hairStyle: pickBySeed(seed + 1, ['short', 'bob', 'bun', 'spike']),
    hairColor: pickBySeed(seed + 3, HAIR_COLORS),
    outfitColor: pickBySeed(seed + 5, OUTFIT_COLORS),
    skinColor: pickBySeed(seed + 7, SKIN_COLORS),
  }
}

function floorPalette(floor: string): FloorPalette {
  const value = String(floor || '').toLowerCase()
  if (value === 'wood') {
    return { base: '#9a816a', accent: '#8b735f', line: 'rgba(74, 59, 48, 0.2)' }
  }
  if (value === 'navy') {
    return { base: '#5b6b7f', accent: '#516173', line: 'rgba(210, 222, 234, 0.12)' }
  }
  if (value === 'hall') {
    return { base: '#b4bdc9', accent: '#aab4c0', line: 'rgba(102, 119, 139, 0.14)' }
  }
  if (value === 'void') {
    return { base: '#9ea9b8', accent: '#95a1b2', line: 'rgba(92, 106, 124, 0.14)' }
  }
  return { base: '#adb8c5', accent: '#a4afbc', line: 'rgba(96, 114, 135, 0.14)' }
}

function drawMapLayer(canvas: HTMLCanvasElement, manifest: SimulatorMapManifest): void {
  const width = manifest.dimensions.width * manifest.tile_size
  const height = manifest.dimensions.height * manifest.tile_size
  if (canvas.width !== width) canvas.width = width
  if (canvas.height !== height) canvas.height = height

  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const tile = manifest.tile_size

  ctx.imageSmoothingEnabled = false
  ctx.clearRect(0, 0, width, height)
  ctx.fillStyle = '#a8b3c1'
  ctx.fillRect(0, 0, width, height)

  for (const zone of manifest.zones) {
    const palette = floorPalette(zone.floor)
    const x = zone.x * tile
    const y = zone.y * tile
    const w = zone.w * tile
    const h = zone.h * tile
    ctx.fillStyle = palette.base
    ctx.fillRect(x, y, w, h)

    ctx.fillStyle = palette.accent
    for (let py = y; py < y + h; py += tile * 2) {
      ctx.fillRect(x, py, w, 1)
    }

    ctx.strokeStyle = palette.line
    for (let px = x; px <= x + w; px += tile) {
      ctx.beginPath()
      ctx.moveTo(px + 0.5, y)
      ctx.lineTo(px + 0.5, y + h)
      ctx.stroke()
    }
    for (let py = y; py <= y + h; py += tile) {
      ctx.beginPath()
      ctx.moveTo(x, py + 0.5)
      ctx.lineTo(x + w, py + 0.5)
      ctx.stroke()
    }
  }

  ctx.fillStyle = '#586678'
  for (const wall of manifest.walls) {
    const x = wall.x * tile
    const y = wall.y * tile
    const w = wall.w * tile
    const h = wall.h * tile
    ctx.fillRect(x, y, w, h)
    ctx.fillStyle = 'rgba(223, 232, 242, 0.2)'
    for (let py = y; py < y + h; py += 4) {
      ctx.fillRect(x, py, w, 1)
    }
    ctx.fillStyle = '#586678'
  }
}

function getZoneById(manifest: SimulatorMapManifest, zoneId: string | null | undefined): SimulatorZone | null {
  if (!zoneId) return null
  return manifest.zones.find((item) => item.id === zoneId) || null
}

function randomPointInZone(zone: SimulatorZone): ActorTarget {
  return {
    x: clamp(zone.x + 1 + Math.random() * (zone.w - 2), zone.x + 0.5, zone.x + zone.w - 0.6),
    y: clamp(zone.y + 1 + Math.random() * (zone.h - 2), zone.y + 0.5, zone.y + zone.h - 0.6),
  }
}

function furnitureAnchor(furniture: SimulatorFurniture): ActorTarget {
  const centerX = furniture.x + furniture.w / 2
  const centerY = furniture.y + furniture.h / 2
  const facing = String(furniture.facing || '').toLowerCase()

  if (facing === 'north') return { x: centerX, y: furniture.y + furniture.h + 0.25 }
  if (facing === 'south') return { x: centerX, y: furniture.y - 0.25 }
  if (facing === 'west') return { x: furniture.x + furniture.w + 0.25, y: centerY }
  if (facing === 'east') return { x: furniture.x - 0.25, y: centerY }

  return { x: centerX, y: centerY }
}

function toTaskKind(interaction: string): TaskKind {
  const value = String(interaction || '').toLowerCase()
  if (value === 'rest') return 'rest'
  if (value === 'meeting') return 'meeting'
  if (value === 'drink') return 'drink'
  if (value === 'library') return 'library'
  if (value === 'snack') return 'snack'
  if (value === 'planning') return 'planning'
  return 'work'
}

function resolveObjectiveTask(needs: ActorNeeds): TaskKind {
  if (needs.fatigue >= 72) return 'rest'
  if (needs.thirst >= 66) return 'drink'
  if (needs.focus <= 35) return 'meeting'
  return 'work'
}

function scoreFurniture(
  actor: OfficeActor,
  furniture: SimulatorFurniture,
  task: TaskKind,
  occupancy: Record<string, string>
): number {
  const anchor = furnitureAnchor(furniture)
  const distanceScore = distance({ x: actor.x, y: actor.y }, anchor)
  const occupiedBy = occupancy[furniture.id]
  const occupiedPenalty = furniture.is_occupiable && occupiedBy && occupiedBy !== actor.id ? 1000 : 0
  const menuBoost = furniture.has_menu ? -0.2 : 0
  const kindBoost = furniture.kind === 'sofa' && task === 'rest' ? -0.5 : 0
  return distanceScore + occupiedPenalty + menuBoost + kindBoost
}

function pickFurnitureForTask(
  actor: OfficeActor,
  task: TaskKind,
  manifest: SimulatorMapManifest,
  occupancy: Record<string, string>
): SimulatorFurniture | null {
  const preferredInteractions =
    task === 'work'
      ? new Set(['work', 'library'])
      : task === 'rest'
        ? new Set(['rest'])
        : task === 'drink'
          ? new Set(['drink', 'snack'])
          : task === 'meeting'
            ? new Set(['meeting', 'planning'])
            : new Set([task])

  const candidates = manifest.furniture.filter((item) => preferredInteractions.has(String(item.interaction || '').toLowerCase()))
  if (!candidates.length) return null

  const sorted = [...candidates].sort((a, b) => scoreFurniture(actor, a, task, occupancy) - scoreFurniture(actor, b, task, occupancy))
  return sorted[0] || null
}

function isBlockedByWalls(x: number, y: number, walls: SimulatorWall[]): boolean {
  return walls.some((wall) => pointInRect(x, y, wall))
}

function isBlockedByFurniture(x: number, y: number, furniture: SimulatorFurniture[]): boolean {
  return furniture.some((item) => {
    const padding = 0.1
    return x >= item.x - padding
      && x <= item.x + item.w + padding
      && y >= item.y - padding
      && y <= item.y + item.h + padding
  })
}

function updateNeedsDuringTask(needs: ActorNeeds, task: TaskKind | null, deltaScale: number): ActorNeeds {
  const next = { ...needs }
  next.fatigue = saturateNeed(next.fatigue + 0.08 * deltaScale)
  next.thirst = saturateNeed(next.thirst + 0.1 * deltaScale)
  next.focus = saturateNeed(next.focus - 0.06 * deltaScale)

  if (!task) return next

  if (task === 'rest') {
    next.fatigue = saturateNeed(next.fatigue - 0.55 * deltaScale)
    next.focus = saturateNeed(next.focus + 0.12 * deltaScale)
  }
  if (task === 'drink' || task === 'snack') {
    next.thirst = saturateNeed(next.thirst - 0.9 * deltaScale)
    next.focus = saturateNeed(next.focus + 0.04 * deltaScale)
  }
  if (task === 'work' || task === 'library' || task === 'planning') {
    next.focus = saturateNeed(next.focus + 0.25 * deltaScale)
  }
  if (task === 'meeting') {
    next.focus = saturateNeed(next.focus + 0.18 * deltaScale)
    next.fatigue = saturateNeed(next.fatigue + 0.03 * deltaScale)
  }

  return next
}

function taskToMood(task: TaskKind | null): ActorMood {
  if (task === 'rest') return 'resting'
  if (task === 'meeting') return 'meeting'
  if (task === 'drink' || task === 'snack') return 'drinking'
  if (task === 'work' || task === 'library' || task === 'planning') return 'working'
  return 'idle'
}

function buildTaskBubble(name: string, task: TaskKind): string {
  if (task === 'rest') return `${name}: 잠시 휴식중...`
  if (task === 'drink') return `${name}: 물 마시는 중`
  if (task === 'snack') return `${name}: 자판기 확인 중`
  if (task === 'meeting') return `${name}: 회의 준비`
  if (task === 'planning') return `${name}: 보드 정리`
  if (task === 'library') return `${name}: 자료 탐색`
  return `${name}: 집중 업무`
}

function buildTaskLog(name: string, furniture: SimulatorFurniture, task: TaskKind): string {
  const action =
    task === 'rest'
      ? '휴식을 시작'
      : task === 'drink'
        ? '정수기로 이동'
        : task === 'snack'
          ? '자판기를 사용'
          : task === 'meeting'
            ? '회의를 시작'
            : task === 'planning'
              ? '화이트보드에 계획을 기록'
              : task === 'library'
                ? '자료를 탐색'
                : '업무에 몰입'
  return `${name} · ${furniture.label} · ${action}`
}

function createActorsFromRoster(
  instances: PixelAIInstance[],
  mode: EntryMode,
  manifest: SimulatorMapManifest,
): OfficeActor[] {
  const now = Date.now()
  const aiSpawns = manifest.spawn_points.ai
  const actors: OfficeActor[] = instances.map((ai, index) => {
    const spawn = aiSpawns[index % Math.max(aiSpawns.length, 1)] || { x: 4 + index, y: 4 + index }
    const category = normalizeCategory(ai.category)
    return {
      id: createId('ai'),
      kind: 'ai',
      name: ai.name || `AI ${index + 1}`,
      aiInstanceId: ai.ai_instance_id,
      category,
      x: spawn.x,
      y: spawn.y,
      dir: 'south',
      mood: 'idle',
      needs: {
        fatigue: 18 + (index % 5) * 7,
        thirst: 20 + (index % 4) * 8,
        focus: 76 - (index % 4) * 6,
      },
      persona: buildPersona(ai.ai_instance_id, category),
      targetPoint: null,
      targetFurnitureId: null,
      task: null,
      taskUntil: 0,
      nextDecisionAt: now + Math.random() * 1200,
      bubble: '업무 대기',
      bubbleUntil: now + 1400,
      lockUntil: 0,
    }
  })

  if (mode !== 'account') {
    return actors
  }

  const playerSpawn = manifest.spawn_points.player[0] || { x: 3, y: manifest.dimensions.height - 3 }
  actors.push({
    id: createId('player'),
    kind: 'player',
    name: 'Player',
    aiInstanceId: null,
    category: 'player',
    x: playerSpawn.x,
    y: playerSpawn.y,
    dir: 'south',
    mood: 'idle',
    needs: {
      fatigue: 0,
      thirst: 0,
      focus: 0,
    },
    persona: {
      hairStyle: 'short',
      hairColor: '#2b3a56',
      outfitColor: '#8d7e4f',
      skinColor: '#d8b89e',
    },
    targetPoint: null,
    targetFurnitureId: null,
    task: null,
    taskUntil: 0,
    nextDecisionAt: now,
    bubble: 'WASD / Arrow',
    bubbleUntil: now + 3000,
    lockUntil: 0,
  })

  return actors
}

function extractTextFromContentLike(value: unknown, depth = 0): string {
  if (depth > 6 || value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (Array.isArray(value)) {
    return value
      .map((item) => extractTextFromContentLike(item, depth + 1))
      .filter(Boolean)
      .join(' ')
      .trim()
  }
  if (typeof value !== 'object') return ''

  const record = value as Record<string, unknown>

  const delta = record.delta
  if (typeof delta === 'string' && delta) return delta
  if (delta && typeof delta === 'object') {
    const deltaRecord = delta as Record<string, unknown>
    if (typeof deltaRecord.text === 'string' && deltaRecord.text) return deltaRecord.text
    if (typeof deltaRecord.content === 'string' && deltaRecord.content) return deltaRecord.content
  }

  const keys = ['text', 'content', 'token', 'final_response', 'ui_stream', 'final_output', 'message', 'result', 'output', 'ucf']
  for (const key of keys) {
    const text = extractTextFromContentLike(record[key], depth + 1)
    if (text) return text
  }

  return ''
}

function extractTextFromSegments(value: unknown): string {
  if (!Array.isArray(value)) return ''
  return value
    .map((segment) => {
      if (!segment || typeof segment !== 'object') return ''
      const record = segment as Record<string, unknown>
      if (record.type !== 'content') return ''
      return extractTextFromContentLike(record.text ?? record.content)
    })
    .filter(Boolean)
    .join('')
}

function extractEventText(event: SSEEvent, eventType: string): string {
  const payload = event.data
  if (typeof payload === 'string') return payload
  if (!payload || typeof payload !== 'object') return ''

  const record = payload as Record<string, unknown>

  if (eventType === 'cognitive_segments_update') {
    const fromSegments = extractTextFromSegments(record.segments)
    if (fromSegments) return fromSegments
  }

  if (TOKEN_EVENT_TYPES.has(eventType)) {
    const tokenText = extractTextFromContentLike({
      delta: record.delta,
      content: record.content,
      token: record.token,
      text: record.text,
    })
    if (tokenText) return tokenText
  }

  if (TERMINAL_TEXT_EVENT_TYPES.has(eventType)) {
    const terminalText = extractTextFromContentLike({
      final_response: record.final_response,
      ui_stream: record.ui_stream,
      final_output: record.final_output,
      content: record.content,
      text: record.text,
    })
    if (terminalText) return terminalText
  }

  if (record.data && typeof record.data === 'object') {
    return extractEventText({ ...event, data: record.data as Record<string, unknown> }, eventType)
  }

  return ''
}

function mergeSnapshotText(current: string, incoming: string): string {
  if (!incoming) return current
  if (!current) return incoming
  if (current === incoming) return current
  if (incoming.startsWith(current)) return incoming
  if (current.startsWith(incoming)) return current
  if (current.endsWith(incoming)) return current
  return `${current}${incoming}`
}

function extractSessionId(event: SSEEvent): string | null {
  if (!event.data || typeof event.data !== 'object') return null
  const value = (event.data as Record<string, unknown>).session_id
  return typeof value === 'string' && value.trim() ? value : null
}

function extractErrorMessage(event: SSEEvent): string | null {
  if (typeof event.data === 'string' && event.data.trim()) return event.data
  if (!event.data || typeof event.data !== 'object') return null
  const record = event.data as Record<string, unknown>
  if (typeof record.detail === 'string' && record.detail.trim()) return record.detail
  if (typeof record.error === 'string' && record.error.trim()) return record.error
  return null
}

function isAbortError(error: unknown): boolean {
  return Boolean(error && typeof error === 'object' && (error as { name?: string }).name === 'AbortError')
}

function occupancyChanged(prev: Record<string, string>, next: Record<string, string>): boolean {
  const prevKeys = Object.keys(prev)
  const nextKeys = Object.keys(next)
  if (prevKeys.length !== nextKeys.length) return true
  for (const key of prevKeys) {
    if (prev[key] !== next[key]) return true
  }
  return false
}

function miniName(name: string): string {
  const compact = String(name || '').trim()
  return compact ? compact.slice(0, 1).toUpperCase() : '?'
}

export default function PixelRecruitmentWorkspace() {
  const [mapManifest, setMapManifest] = useState<SimulatorMapManifest>(EMPTY_SIMULATOR_MAP_MANIFEST)
  const [mapLoading, setMapLoading] = useState(true)
  const [mapError, setMapError] = useState<string | null>(null)

  const [entryMode, setEntryMode] = useState<EntryMode>('ai_token')
  const [tokenInput, setTokenInput] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')

  const [authToken, setAuthToken] = useState<string | null>(null)
  const [connectedMode, setConnectedMode] = useState<EntryMode | null>(null)
  const [isConnecting, setIsConnecting] = useState(false)
  const [connectionError, setConnectionError] = useState<string | null>(null)

  const [roster, setRoster] = useState<PixelAIInstance[]>([])
  const [actors, setActors] = useState<OfficeActor[]>([])
  const [selectedActorId, setSelectedActorId] = useState<string | null>(null)
  const [hoveredActorId, setHoveredActorId] = useState<string | null>(null)
  const [selectedFurnitureId, setSelectedFurnitureId] = useState<string | null>(null)
  const [worldEvents, setWorldEvents] = useState<WorldEvent[]>([])

  const [chatInput, setChatInput] = useState('')
  const [chatByAi, setChatByAi] = useState<Record<string, ChatEntry[]>>({})
  const [streamingAiId, setStreamingAiId] = useState<string | null>(null)
  const [occupancyVersion, setOccupancyVersion] = useState(0)

  const chatFeedRef = useRef<HTMLDivElement | null>(null)
  const mapCanvasRef = useRef<HTMLCanvasElement | null>(null)
  const actorsRef = useRef<OfficeActor[]>([])
  const sessionsByAiRef = useRef<Record<string, string>>({})
  const streamAbortRef = useRef<AbortController | null>(null)
  const occupancyRef = useRef<Record<string, string>>({})
  const playerIntentRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 })
  const lastSimulationTickAtRef = useRef<number | null>(null)

  useEffect(() => {
    actorsRef.current = actors
  }, [actors])

  const appendWorldEvent = useCallback((text: string) => {
    const next: WorldEvent = {
      id: createId('event'),
      text,
      ts: Date.now(),
    }
    setWorldEvents((prev) => [next, ...prev].slice(0, 60))
  }, [])

  const selectedActor = useMemo(
    () => actors.find((item) => item.id === selectedActorId) || null,
    [actors, selectedActorId]
  )

  const selectedAIActor = useMemo(() => {
    if (!selectedActor || selectedActor.kind !== 'ai' || !selectedActor.aiInstanceId) return null
    return selectedActor
  }, [selectedActor])

  const selectedFurniture = useMemo(() => {
    if (!selectedFurnitureId) return null
    return mapManifest.furniture.find((item) => item.id === selectedFurnitureId) || null
  }, [mapManifest.furniture, selectedFurnitureId])

  const categoryStats = useMemo(() => {
    const grouped: Record<string, number> = {}
    for (const ai of roster) {
      const key = normalizeCategory(ai.category)
      grouped[key] = (grouped[key] || 0) + 1
    }
    return Object.entries(grouped).sort((a, b) => a[0].localeCompare(b[0]))
  }, [roster])

  const selectedChatLog = useMemo(() => {
    if (!selectedAIActor?.aiInstanceId) return []
    return chatByAi[selectedAIActor.aiInstanceId] || []
  }, [chatByAi, selectedAIActor])

  const stagePixelSize = useMemo(() => ({
    width: mapManifest.dimensions.width * mapManifest.tile_size,
    height: mapManifest.dimensions.height * mapManifest.tile_size,
  }), [mapManifest])

  useEffect(() => {
    const canvas = mapCanvasRef.current
    if (!canvas) return
    drawMapLayer(canvas, mapManifest)
  }, [mapManifest, stagePixelSize.height, stagePixelSize.width])

  const patchActorByAiId = useCallback((aiId: string, updater: (actor: OfficeActor) => OfficeActor) => {
    setActors((prev) => {
      const index = prev.findIndex((actor) => actor.aiInstanceId === aiId)
      if (index < 0) return prev
      const current = prev[index]
      const updated = updater(current)
      if (updated === current) return prev
      const next = prev.slice()
      next[index] = updated
      return next
    })
  }, [])

  const applyConnectedActors = useCallback((token: string, mode: EntryMode, instances: PixelAIInstance[]) => {
    const nextActors = createActorsFromRoster(instances, mode, mapManifest)

    setAuthToken(token)
    setConnectedMode(mode)
    setConnectionError(null)
    setRoster(instances)
    setActors(nextActors)
    actorsRef.current = nextActors
    occupancyRef.current = {}
    sessionsByAiRef.current = {}
    setChatByAi({})

    const firstAi = nextActors.find((item) => item.kind === 'ai')
    setSelectedActorId(firstAi?.id || nextActors[0]?.id || null)
    appendWorldEvent(
      mode === 'account'
        ? `계정 로그인 완료: ${instances.length}명의 AI가 Living Office에 배치되었습니다.`
        : `AI 토큰 연결 완료: ${instances.length}명의 AI가 Living Office에 합류했습니다.`
    )
  }, [appendWorldEvent, mapManifest])

  const connectWithToken = useCallback(async (tokenRaw: string, mode: EntryMode, persistToken: boolean) => {
    const token = tokenRaw.trim()
    if (!token) {
      setConnectionError('토큰이 비어 있습니다.')
      return
    }

    setIsConnecting(true)
    setConnectionError(null)
    try {
      const instances = await fetchAccessibleAIInstances(token)
      if (!instances.length) {
        throw new Error('접근 가능한 AI 인스턴스가 없습니다.')
      }

      if (persistToken && mode === 'account') {
        localStorage.setItem('kait_token', token)
      }
      if (mode === 'ai_token') {
        setTokenInput(token)
      }

      applyConnectedActors(token, mode, instances)
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      setConnectionError(message)
      appendWorldEvent(`연결 실패: ${message}`)
    } finally {
      setIsConnecting(false)
    }
  }, [appendWorldEvent, applyConnectedActors])

  const handleTokenConnect = useCallback(async () => {
    setEntryMode('ai_token')
    await connectWithToken(tokenInput, 'ai_token', false)
  }, [connectWithToken, tokenInput])

  const handleAccountLogin = useCallback(async (event: FormEvent) => {
    event.preventDefault()
    setEntryMode('account')
    setIsConnecting(true)
    setConnectionError(null)
    try {
      const token = await loginWithAccount(email.trim(), password)
      await connectWithToken(token, 'account', true)
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      setConnectionError(message)
      appendWorldEvent(`로그인 실패: ${message}`)
    } finally {
      setIsConnecting(false)
    }
  }, [appendWorldEvent, connectWithToken, email, password])

  const handleLoadSavedToken = useCallback(async () => {
    const stored = String(localStorage.getItem('kait_token') || '').trim()
    if (!stored) {
      setConnectionError('저장된 계정 토큰이 없습니다.')
      return
    }
    const mode: EntryMode = stored.startsWith('kait_ai_') ? 'ai_token' : 'account'
    setEntryMode(mode)
    await connectWithToken(stored, mode, false)
  }, [connectWithToken])

  const handleDisconnect = useCallback(() => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null

    if (connectedMode === 'account') {
      localStorage.removeItem('kait_token')
    }

    setAuthToken(null)
    setConnectedMode(null)
    setConnectionError(null)
    setRoster([])
    setActors([])
    setSelectedActorId(null)
    setSelectedFurnitureId(null)
    setChatByAi({})
    setStreamingAiId(null)

    actorsRef.current = []
    occupancyRef.current = {}
    sessionsByAiRef.current = {}
    lastSimulationTickAtRef.current = null

    appendWorldEvent('Living Office 연결을 종료했습니다.')
  }, [appendWorldEvent, connectedMode])

  const handleSendChat = useCallback(async (event: FormEvent) => {
    event.preventDefault()

    if (!authToken) {
      setConnectionError('먼저 토큰 또는 계정 로그인으로 연결하세요.')
      return
    }
    if (!selectedAIActor?.aiInstanceId) {
      setConnectionError('대화할 AI 캐릭터를 선택하세요.')
      return
    }

    const message = chatInput.trim()
    if (!message) return

    const aiId = selectedAIActor.aiInstanceId
    const sessionId = sessionsByAiRef.current[aiId] || createSessionId()
    sessionsByAiRef.current[aiId] = sessionId

    const userEntry: ChatEntry = {
      id: createId('chat_user'),
      role: 'user',
      text: message,
    }
    const assistantEntryId = createId('chat_assistant')
    const assistantEntry: ChatEntry = {
      id: assistantEntryId,
      role: 'assistant',
      text: '',
      streaming: true,
    }

    setChatInput('')
    setConnectionError(null)
    setStreamingAiId(aiId)

    setChatByAi((prev) => {
      const current = prev[aiId] || []
      return { ...prev, [aiId]: [...current, userEntry, assistantEntry] }
    })

    patchActorByAiId(aiId, (actor) => ({
      ...actor,
      mood: 'chatting',
      bubble: `${actor.name}: ...`,
      bubbleUntil: Date.now() + 2200,
      lockUntil: Date.now() + 900,
    }))

    streamAbortRef.current?.abort()
    const abortController = new AbortController()
    streamAbortRef.current = abortController

    let assistantTextBuffer = ''
    let receivedText = false
    let flushTimerId: number | null = null
    let pendingBubbleChunk = ''
    let lastSyncedAssistantText = ''

    const flushStreamUi = (force: boolean) => {
      const hasTextChange = assistantTextBuffer !== lastSyncedAssistantText
      if (hasTextChange || force) {
        const nextText = assistantTextBuffer
        setChatByAi((prev) => {
          const target = prev[aiId] || []
          return {
            ...prev,
            [aiId]: target.map((entry) => {
              if (entry.id !== assistantEntryId) return entry
              return {
                ...entry,
                text: nextText,
                streaming: true,
              }
            }),
          }
        })
        lastSyncedAssistantText = nextText
      }

      if (pendingBubbleChunk || force) {
        const bubbleChunk = pendingBubbleChunk || assistantTextBuffer
        patchActorByAiId(aiId, (actor) => ({
          ...actor,
          mood: 'chatting',
          bubble: `${actor.name}: ${bubbleChunk.slice(-20)}`,
          bubbleUntil: Date.now() + 2600,
          lockUntil: Date.now() + 900,
        }))
        pendingBubbleChunk = ''
      }
    }

    const scheduleStreamUiFlush = () => {
      if (flushTimerId !== null) return
      flushTimerId = window.setTimeout(() => {
        flushTimerId = null
        flushStreamUi(false)
      }, STREAM_UI_FLUSH_MS)
    }

    try {
      await streamConversationTurn({
        token: authToken,
        aiInstanceId: aiId,
        sessionId,
        userMessage: message,
        signal: abortController.signal,
        onEvent: (streamEvent: SSEEvent) => {
          const eventType = String(streamEvent.event || '').trim()
          const nextSessionId = extractSessionId(streamEvent)
          if (nextSessionId) {
            sessionsByAiRef.current[aiId] = nextSessionId
          }

          const chunk = extractEventText(streamEvent, eventType)
          if (chunk && (TOKEN_EVENT_TYPES.has(eventType) || TERMINAL_TEXT_EVENT_TYPES.has(eventType))) {
            receivedText = true
            assistantTextBuffer = SNAPSHOT_TEXT_EVENT_TYPES.has(eventType)
              ? mergeSnapshotText(assistantTextBuffer, chunk)
              : `${assistantTextBuffer}${chunk}`
            pendingBubbleChunk = chunk
            scheduleStreamUiFlush()
          }

          if (eventType === 'error') {
            if (flushTimerId !== null) {
              window.clearTimeout(flushTimerId)
              flushTimerId = null
            }
            flushStreamUi(true)
            const errorMessage = extractErrorMessage(streamEvent) || '스트리밍 중 오류가 발생했습니다.'
            setChatByAi((prev) => {
              const target = prev[aiId] || []
              return {
                ...prev,
                [aiId]: target.map((entry) => {
                  if (entry.id !== assistantEntryId) return entry
                  return {
                    ...entry,
                    text: entry.text || errorMessage,
                    streaming: false,
                  }
                }),
              }
            })
          }
        },
      })

      if (flushTimerId !== null) {
        window.clearTimeout(flushTimerId)
        flushTimerId = null
      }
      flushStreamUi(true)

      setChatByAi((prev) => {
        const target = prev[aiId] || []
        return {
          ...prev,
          [aiId]: target.map((entry) => {
            if (entry.id !== assistantEntryId) return entry
            return {
              ...entry,
              text: entry.text || (receivedText ? entry.text : '응답이 비텍스트 형식으로 반환되었습니다.'),
              streaming: false,
            }
          }),
        }
      })

      patchActorByAiId(aiId, (actor) => ({
        ...actor,
        mood: 'idle',
        bubble: `${actor.name}: 답변 완료`,
        bubbleUntil: Date.now() + 1900,
        lockUntil: Date.now() + 500,
      }))
      appendWorldEvent(`${selectedAIActor.name}의 대화 스트림이 완료되었습니다.`)
    } catch (error) {
      if (isAbortError(error)) return
      const messageText = error instanceof Error ? error.message : String(error)
      if (flushTimerId !== null) {
        window.clearTimeout(flushTimerId)
        flushTimerId = null
      }
      setConnectionError(messageText)
      appendWorldEvent(`대화 스트리밍 실패: ${messageText}`)

      setChatByAi((prev) => {
        const target = prev[aiId] || []
        return {
          ...prev,
          [aiId]: target.map((entry) => {
            if (entry.id !== assistantEntryId) return entry
            return {
              ...entry,
              text: entry.text || messageText,
              streaming: false,
            }
          }),
        }
      })

      patchActorByAiId(aiId, (actor) => ({
        ...actor,
        mood: 'idle',
        bubble: `${actor.name}: 연결 오류`,
        bubbleUntil: Date.now() + 1800,
        lockUntil: Date.now() + 300,
      }))
    } finally {
      if (flushTimerId !== null) {
        window.clearTimeout(flushTimerId)
      }
      setStreamingAiId((current) => (current === aiId ? null : current))
      if (streamAbortRef.current === abortController) {
        streamAbortRef.current = null
      }
    }
  }, [
    appendWorldEvent,
    authToken,
    chatInput,
    patchActorByAiId,
    selectedAIActor,
  ])

  useEffect(() => {
    setMapLoading(true)
    setMapError(null)
    fetchSimulatorMapManifest()
      .then((manifest) => {
        setMapManifest(manifest)
      })
      .catch((error) => {
        const message = error instanceof Error ? error.message : String(error)
        setMapError(message)
        appendWorldEvent(`맵 계약 로드 실패: ${message}`)
      })
      .finally(() => setMapLoading(false))
  }, [appendWorldEvent])

  useEffect(() => {
    const saved = String(localStorage.getItem('kait_token') || '').trim()
    if (!saved) return
    const mode: EntryMode = saved.startsWith('kait_ai_') ? 'ai_token' : 'account'
    setEntryMode(mode)
    void connectWithToken(saved, mode, false)
  }, [connectWithToken])

  useEffect(() => {
    const pressed = new Set<string>()
    const keyToIntent: Record<string, { x: number; y: number }> = {
      ArrowLeft: { x: -1, y: 0 },
      ArrowRight: { x: 1, y: 0 },
      ArrowUp: { x: 0, y: -1 },
      ArrowDown: { x: 0, y: 1 },
      a: { x: -1, y: 0 },
      d: { x: 1, y: 0 },
      w: { x: 0, y: -1 },
      s: { x: 0, y: 1 },
    }

    const applyIntent = () => {
      let x = 0
      let y = 0
      pressed.forEach((key) => {
        const vec = keyToIntent[key]
        if (!vec) return
        x += vec.x
        y += vec.y
      })
      playerIntentRef.current = {
        x: clamp(x, -1, 1),
        y: clamp(y, -1, 1),
      }
    }

    const onKeyDown = (event: KeyboardEvent) => {
      const key = event.key.length === 1 ? event.key.toLowerCase() : event.key
      if (!keyToIntent[key]) return
      pressed.add(key)
      applyIntent()
    }

    const onKeyUp = (event: KeyboardEvent) => {
      const key = event.key.length === 1 ? event.key.toLowerCase() : event.key
      if (!keyToIntent[key]) return
      pressed.delete(key)
      applyIntent()
    }

    window.addEventListener('keydown', onKeyDown)
    window.addEventListener('keyup', onKeyUp)

    return () => {
      window.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('keyup', onKeyUp)
      playerIntentRef.current = { x: 0, y: 0 }
    }
  }, [])

  useEffect(() => {
    if (!authToken) {
      lastSimulationTickAtRef.current = null
      return
    }

    const runSimulationStep = (elapsedMs: number) => {
      const now = Date.now()
      const deltaScale = clamp(elapsedMs / LEGACY_SIMULATION_TICK_MS, 0.35, 3)
      lastSimulationTickAtRef.current = now
      const currentActors = actorsRef.current
      if (!currentActors.length) return

      const nextOccupancy = { ...occupancyRef.current }
      const logs: string[] = []

      const nextActors = currentActors.map((actor) => {
        const next: OfficeActor = {
          ...actor,
          needs: { ...actor.needs },
        }

        if (next.kind === 'player') {
          const moveSpeed = 0.22 * deltaScale
          const desiredX = clamp(next.x + playerIntentRef.current.x * moveSpeed, 1.15, mapManifest.dimensions.width - 1.2)
          const desiredY = clamp(next.y + playerIntentRef.current.y * moveSpeed, 1.15, mapManifest.dimensions.height - 1.2)

          const xBlocked = isBlockedByWalls(desiredX, next.y, mapManifest.walls) || isBlockedByFurniture(desiredX, next.y, mapManifest.furniture)
          const yBlocked = isBlockedByWalls(next.x, desiredY, mapManifest.walls) || isBlockedByFurniture(next.x, desiredY, mapManifest.furniture)

          if (!xBlocked) next.x = desiredX
          if (!yBlocked) next.y = desiredY

          if (Math.abs(playerIntentRef.current.x) > 0 || Math.abs(playerIntentRef.current.y) > 0) {
            next.dir = resolveDirection(playerIntentRef.current.x, playerIntentRef.current.y, next.dir)
            next.mood = 'walking'
          } else {
            next.mood = 'idle'
          }

          if (next.bubbleUntil < now && next.bubble) {
            next.bubble = ''
          }

          return next
        }

        next.needs = updateNeedsDuringTask(next.needs, next.task, deltaScale)

        if (next.lockUntil > now) {
          return next
        }

        if (next.task && next.taskUntil > now) {
          next.mood = taskToMood(next.task)
          if (next.targetFurnitureId) {
            const targetFurniture = mapManifest.furniture.find((item) => item.id === next.targetFurnitureId)
            if (targetFurniture) {
              const anchor = furnitureAnchor(targetFurniture)
              next.x = anchor.x
              next.y = anchor.y
              next.dir = resolveDirection(anchor.x - next.x, anchor.y - next.y, next.dir)
            }
          }
          if (next.bubbleUntil < now) {
            next.bubble = buildTaskBubble(next.name, next.task)
            next.bubbleUntil = now + 1800
          }
          return next
        }

        if (next.task && next.taskUntil <= now) {
          if (next.targetFurnitureId && nextOccupancy[next.targetFurnitureId] === next.id) {
            delete nextOccupancy[next.targetFurnitureId]
          }
          next.task = null
          next.taskUntil = 0
          next.targetFurnitureId = null
          next.targetPoint = null
          next.nextDecisionAt = now + 400 + Math.random() * 700
          next.mood = 'idle'
          next.bubble = `${next.name}: 다음 업무로 이동`
          next.bubbleUntil = now + 1800
        }

        if (!next.targetPoint || now >= next.nextDecisionAt) {
          const objective = resolveObjectiveTask(next.needs)
          const targetFurniture = pickFurnitureForTask(next, objective, mapManifest, nextOccupancy)

          if (targetFurniture) {
            next.targetFurnitureId = targetFurniture.id
            next.targetPoint = furnitureAnchor(targetFurniture)
            next.nextDecisionAt = now + 2400 + Math.random() * 2400
            next.bubble = `${targetFurniture.label}로 이동`
            next.bubbleUntil = now + 1800
          } else {
            const preferredZone = getZoneById(mapManifest, 'workspace') || mapManifest.zones[0]
            next.targetPoint = preferredZone ? randomPointInZone(preferredZone) : { x: next.x, y: next.y }
            next.targetFurnitureId = null
            next.nextDecisionAt = now + 1800 + Math.random() * 1800
            next.bubble = `${next.name}: 경로 재탐색`
            next.bubbleUntil = now + 1200
          }
        }

        if (!next.targetPoint) {
          next.mood = 'idle'
          return next
        }

        const dx = next.targetPoint.x - next.x
        const dy = next.targetPoint.y - next.y
        const dist = Math.hypot(dx, dy)

        if (dist < 0.18) {
          next.x = next.targetPoint.x
          next.y = next.targetPoint.y
          const targetFurniture = next.targetFurnitureId
            ? mapManifest.furniture.find((item) => item.id === next.targetFurnitureId)
            : null

          if (targetFurniture) {
            const occupiedBy = nextOccupancy[targetFurniture.id]
            const canOccupy = !targetFurniture.is_occupiable || !occupiedBy || occupiedBy === next.id
            if (canOccupy) {
              const task = toTaskKind(targetFurniture.interaction)
              if (targetFurniture.is_occupiable) {
                nextOccupancy[targetFurniture.id] = next.id
              }
              next.task = task
              next.taskUntil = now + 2800 + Math.random() * 3600
              next.nextDecisionAt = next.taskUntil + 300
              next.mood = taskToMood(task)
              next.bubble = buildTaskBubble(next.name, task)
              next.bubbleUntil = now + 2400
              logs.push(buildTaskLog(next.name, targetFurniture, task))
            } else {
              next.targetPoint = null
              next.targetFurnitureId = null
              next.nextDecisionAt = now + 900
              next.bubble = `${next.name}: 좌석 대기`
              next.bubbleUntil = now + 1400
            }
          } else {
            next.targetPoint = null
            next.nextDecisionAt = now + 800
            next.mood = 'idle'
          }

          return next
        }

        const speed = 0.14 * deltaScale
        const nx = next.x + (dx / dist) * speed
        const ny = next.y + (dy / dist) * speed

        next.x = clamp(nx, 1.1, mapManifest.dimensions.width - 1.1)
        next.y = clamp(ny, 1.1, mapManifest.dimensions.height - 1.1)
        next.dir = resolveDirection(dx, dy, next.dir)
        next.mood = 'walking'

        if (next.bubble && next.bubbleUntil < now) {
          next.bubble = ''
        }

        return next
      })

      actorsRef.current = nextActors
      setActors(nextActors)

      if (occupancyChanged(occupancyRef.current, nextOccupancy)) {
        occupancyRef.current = nextOccupancy
        setOccupancyVersion((value) => value + 1)
      }

      if (logs.length) {
        logs.forEach((line) => appendWorldEvent(line))
      }
    }

    let rafId: number | null = null
    let lastFrameAt: number | null = null
    let accumulatorMs = 0

    const frame = (frameAt: number) => {
      if (lastFrameAt === null) {
        lastFrameAt = frameAt
        rafId = window.requestAnimationFrame(frame)
        return
      }

      const frameDelta = Math.min(100, frameAt - lastFrameAt)
      lastFrameAt = frameAt
      accumulatorMs += frameDelta

      let executed = 0
      while (accumulatorMs >= SIMULATION_TICK_MS && executed < 3) {
        runSimulationStep(SIMULATION_TICK_MS)
        accumulatorMs -= SIMULATION_TICK_MS
        executed += 1
      }

      rafId = window.requestAnimationFrame(frame)
    }

    rafId = window.requestAnimationFrame(frame)
    return () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId)
      }
      lastSimulationTickAtRef.current = null
    }
  }, [appendWorldEvent, authToken, mapManifest])

  useEffect(() => {
    if (!chatFeedRef.current) return
    chatFeedRef.current.scrollTop = chatFeedRef.current.scrollHeight
  }, [selectedChatLog])

  useEffect(() => {
    return () => {
      streamAbortRef.current?.abort()
    }
  }, [])

  const now = Date.now()
  const occupancy = occupancyRef.current
  void occupancyVersion

  return (
    <div className="living-office">
      <header className="living-office__toolbar">
        <div className="living-office__headline">
          <p>Living Office Simulator</p>
          <h1>Top-down AI Floor</h1>
          <small>Room 기반 시뮬레이션 + 이벤트형 스트리밍 대화</small>
        </div>

        <div className="living-office__connect">
          <div className="living-office__entry-tabs" role="tablist" aria-label="Entry mode">
            <button
              type="button"
              role="tab"
              aria-selected={entryMode === 'ai_token'}
              className={entryMode === 'ai_token' ? 'is-active' : ''}
              onClick={() => setEntryMode('ai_token')}
            >
              AI Token
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={entryMode === 'account'}
              className={entryMode === 'account' ? 'is-active' : ''}
              onClick={() => setEntryMode('account')}
            >
              Account
            </button>
          </div>

          {entryMode === 'ai_token' ? (
            <div className="living-office__auth-row">
              <input
                value={tokenInput}
                onChange={(event) => setTokenInput(event.target.value)}
                placeholder="kait_ai_* / kait_dev_* / kait_live_*"
              />
              <button type="button" onClick={() => void handleTokenConnect()} disabled={isConnecting}>
                {isConnecting ? 'Connecting...' : 'Connect'}
              </button>
            </div>
          ) : (
            <form className="living-office__auth-row" onSubmit={(event) => void handleAccountLogin(event)}>
              <input
                type="email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                placeholder="Email"
              />
              <input
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                placeholder="Password"
              />
              <button type="submit" disabled={isConnecting}>
                {isConnecting ? 'Signing...' : 'Login'}
              </button>
            </form>
          )}

          <div className="living-office__auth-actions">
            <button type="button" onClick={() => void handleLoadSavedToken()}>
              Saved Token
            </button>
            <button type="button" onClick={handleDisconnect} disabled={!authToken}>
              {connectedMode === 'account' ? 'Logout' : 'Disconnect'}
            </button>
            <span className={authToken ? 'is-online' : 'is-offline'}>{authToken ? 'Online' : 'Offline'}</span>
          </div>
        </div>
      </header>

      {connectionError ? <p className="living-office__error">{connectionError}</p> : null}
      {mapError ? <p className="living-office__error">맵 로딩 경고: {mapError}</p> : null}

      <div className="living-office__shell">
        <section className="living-office__viewport-panel">
          <div className="living-office__viewport">
            <div
              className="living-office__stage"
              style={{
                width: `${stagePixelSize.width}px`,
                height: `${stagePixelSize.height}px`,
                ['--tile-size' as string]: `${mapManifest.tile_size}px`,
              }}
            >
              <canvas
                ref={mapCanvasRef}
                className="living-office__map-canvas"
                width={stagePixelSize.width}
                height={stagePixelSize.height}
              />

              {mapManifest.zones.map((zone) => (
                <div
                  key={zone.id}
                  className="office-zone-label"
                  style={{
                    left: `${zone.x * mapManifest.tile_size + 6}px`,
                    top: `${zone.y * mapManifest.tile_size + 6}px`,
                  }}
                >
                  {zone.label}
                </div>
              ))}

              {mapManifest.furniture.map((furniture) => {
                const occupiedBy = occupancy[furniture.id]
                const style: CSSProperties = {
                  left: `${furniture.x * mapManifest.tile_size}px`,
                  top: `${furniture.y * mapManifest.tile_size}px`,
                  width: `${furniture.w * mapManifest.tile_size}px`,
                  height: `${furniture.h * mapManifest.tile_size}px`,
                  zIndex: 80 + Math.floor((furniture.y + furniture.h) * 8) + (furniture.depth || 0),
                }

                return (
                  <button
                    key={furniture.id}
                    type="button"
                    className={`office-furniture kind-${furniture.kind} ${selectedFurnitureId === furniture.id ? 'is-selected' : ''}`}
                    style={style}
                    onClick={() => setSelectedFurnitureId(furniture.id)}
                    title={`${furniture.label}${furniture.has_menu ? ' · menu' : ''}`}
                  >
                    <span className="office-furniture__label">{furniture.label}</span>
                    {furniture.has_menu ? <span className="office-furniture__menu">⋯</span> : null}
                    {occupiedBy ? <span className="office-furniture__occupied">●</span> : null}
                  </button>
                )
              })}

              {actors.map((actor) => {
                const isSelected = selectedActorId === actor.id
                const isHovered = hoveredActorId === actor.id
                const showDetail = isSelected || isHovered
                const showBubble = Boolean(actor.bubble) && (actor.bubbleUntil > now || isSelected)

                const style: CSSProperties = {
                  ['--actor-x' as string]: `${actor.x * mapManifest.tile_size}px`,
                  ['--actor-y' as string]: `${actor.y * mapManifest.tile_size}px`,
                  zIndex: 90 + Math.floor(actor.y * 8),
                  ['--hair-color' as string]: actor.persona.hairColor,
                  ['--outfit-color' as string]: actor.persona.outfitColor,
                  ['--skin-color' as string]: actor.persona.skinColor,
                  ['--accent-color' as string]: pickBySeed(hashString(actor.category), CATEGORY_BASE_COLORS),
                }

                return (
                  <button
                    key={actor.id}
                    type="button"
                    className={`office-actor kind-${actor.kind} dir-${actor.dir} mood-${actor.mood} hair-${actor.persona.hairStyle} ${isSelected ? 'is-selected' : ''}`}
                    style={style}
                    onClick={() => setSelectedActorId(actor.id)}
                    onMouseEnter={() => setHoveredActorId(actor.id)}
                    onMouseLeave={() => setHoveredActorId((current) => (current === actor.id ? null : current))}
                  >
                    <span className="office-actor__sprite" />
                    {showDetail ? (
                      <span className="office-actor__name">{actor.name}</span>
                    ) : (
                      <span className="office-actor__name-mini">{miniName(actor.name)}</span>
                    )}
                    {showBubble ? <span className="office-actor__bubble">{actor.bubble}</span> : null}
                    {showDetail && actor.kind === 'ai' ? (
                      <span className="office-actor__detail">
                        F {Math.round(actor.needs.fatigue)} · T {Math.round(actor.needs.thirst)} · C {Math.round(actor.needs.focus)}
                      </span>
                    ) : null}
                  </button>
                )
              })}

              {mapLoading ? <div className="living-office__overlay">맵 로딩 중...</div> : null}
              {!actors.length && !mapLoading ? (
                <div className="living-office__overlay">토큰 또는 계정 로그인 후 AI가 오피스에 입장합니다.</div>
              ) : null}
            </div>
          </div>

          <div className="living-office__viewport-foot">
            <span>Map: {mapManifest.version}</span>
            <span>Tiles: {mapManifest.dimensions.width} × {mapManifest.dimensions.height}</span>
            <span>Furniture: {mapManifest.furniture.length}</span>
            <span>Actors: {actors.length}</span>
          </div>
        </section>

        <aside className="living-office__side-panel">
          <section className="office-card">
            <h2>카테고리 분포</h2>
            {categoryStats.length === 0 ? (
              <p className="muted">AI 입장 후 카테고리 분포가 표시됩니다.</p>
            ) : (
              <div className="office-category-list">
                {categoryStats.map(([category, count]) => (
                  <button
                    key={category}
                    type="button"
                    onClick={() => {
                      const actor = actors.find((item) => item.kind === 'ai' && item.category === category)
                      if (actor) setSelectedActorId(actor.id)
                    }}
                  >
                    <span>{formatCategory(category)}</span>
                    <strong>{count}</strong>
                  </button>
                ))}
              </div>
            )}
          </section>

          <section className="office-card">
            <h2>선택 정보</h2>
            {selectedActor ? (
              <div className="office-details">
                <p><strong>{selectedActor.name}</strong> · {selectedActor.kind === 'player' ? 'Player' : formatCategory(selectedActor.category)}</p>
                {selectedActor.kind === 'ai' ? (
                  <>
                    <p>상태: {selectedActor.mood}</p>
                    <div className="office-need-bars">
                      <label>피로</label>
                      <progress max={100} value={selectedActor.needs.fatigue} />
                      <label>갈증</label>
                      <progress max={100} value={selectedActor.needs.thirst} />
                      <label>집중</label>
                      <progress max={100} value={selectedActor.needs.focus} />
                    </div>
                  </>
                ) : (
                  <p>조작: WASD / Arrow</p>
                )}
              </div>
            ) : (
              <p className="muted">캐릭터를 선택하세요.</p>
            )}

            {selectedFurniture ? (
              <div className="office-furniture-details">
                <p><strong>{selectedFurniture.label}</strong></p>
                <p>{selectedFurniture.zone_id} · {selectedFurniture.kind}</p>
                <p>
                  {selectedFurniture.is_occupiable ? 'occupiable' : 'static'}
                  {' · '}
                  {selectedFurniture.has_menu ? 'has_menu' : 'no_menu'}
                </p>
              </div>
            ) : null}
          </section>

          <section className="office-card office-card--chat">
            <h2>Character Talk</h2>
            {selectedAIActor ? (
              <p className="muted">대상: {selectedAIActor.name}</p>
            ) : (
              <p className="muted">대화할 AI 캐릭터를 선택하세요.</p>
            )}

            <div className="office-chat-feed" ref={chatFeedRef}>
              {selectedChatLog.length === 0 ? (
                <p className="muted">대화 기록 없음</p>
              ) : (
                selectedChatLog.map((entry) => (
                  <div key={entry.id} className={`office-chat-line is-${entry.role}`}>
                    <span>{entry.role}</span>
                    <p>{entry.text || (entry.streaming ? '...' : '')}</p>
                    {entry.streaming ? <em>streaming...</em> : null}
                  </div>
                ))
              )}
            </div>

            <form className="office-chat-form" onSubmit={(event) => void handleSendChat(event)}>
              <input
                value={chatInput}
                onChange={(event) => setChatInput(event.target.value)}
                placeholder={selectedAIActor ? `${selectedAIActor.name}에게 말하기...` : 'AI 선택 필요'}
                disabled={!selectedAIActor || !authToken || streamingAiId === selectedAIActor.aiInstanceId}
              />
              <button
                type="submit"
                disabled={!selectedAIActor || !authToken || !chatInput.trim() || streamingAiId === selectedAIActor.aiInstanceId}
              >
                {streamingAiId === selectedAIActor?.aiInstanceId ? '...' : 'Send'}
              </button>
            </form>
          </section>

          <section className="office-card office-card--events">
            <h2>Event Log</h2>
            <div className="office-event-list">
              {worldEvents.length === 0 ? (
                <p className="muted">이벤트 대기 중</p>
              ) : (
                worldEvents.map((eventItem) => (
                  <p key={eventItem.id}>
                    <time>{new Date(eventItem.ts).toLocaleTimeString()}</time>
                    <span>{eventItem.text}</span>
                  </p>
                ))
              )}
            </div>
          </section>
        </aside>
      </div>
    </div>
  )
}
