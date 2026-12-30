import type { FormEvent } from 'react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { SSEEvent } from './runtime/sse'
import {
  EMPTY_SIMULATOR_MAP_MANIFEST,
  fetchAccessibleAIInstances,
  fetchSimulatorMapManifest,
  loginWithAccount,
  streamConversationTurn,
  type PixelAIInstance,
  type SimulatorMapManifest,
} from './livingWorldApi'
import type {
  EntryMode,
  RuntimeActorSnapshot,
} from './runtime/livingWorldPhaserEngine'
import './styles/living_world.css'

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

const STREAM_UI_FLUSH_MS = 48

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

type LivingWorldPhaserEngineInstance = import('./runtime/livingWorldPhaserEngine').LivingWorldPhaserEngine

type LivingWorldPhaserEngineCtor = typeof import('./runtime/livingWorldPhaserEngine').LivingWorldPhaserEngine

export default function PixelLivingWorldWorkspace() {
  const stageHostRef = useRef<HTMLDivElement | null>(null)
  const engineRef = useRef<LivingWorldPhaserEngineInstance | null>(null)
  const streamAbortRef = useRef<AbortController | null>(null)
  const sessionsByAiRef = useRef<Record<string, string>>({})
  const actorsRef = useRef<RuntimeActorSnapshot[]>([])
  const selectedActorIdRef = useRef<string | null>(null)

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
  const [actors, setActors] = useState<RuntimeActorSnapshot[]>([])
  const [selectedActorId, setSelectedActorId] = useState<string | null>(null)
  const [worldEvents, setWorldEvents] = useState<WorldEvent[]>([])

  const [chatInput, setChatInput] = useState('')
  const [chatByAi, setChatByAi] = useState<Record<string, ChatEntry[]>>({})
  const [streamingAiId, setStreamingAiId] = useState<string | null>(null)

  useEffect(() => {
    actorsRef.current = actors
  }, [actors])

  useEffect(() => {
    selectedActorIdRef.current = selectedActorId
  }, [selectedActorId])

  const appendWorldEvent = useCallback((text: string) => {
    const next: WorldEvent = {
      id: createId('event'),
      text,
      ts: Date.now(),
    }
    setWorldEvents((prev) => [next, ...prev].slice(0, 80))
  }, [])

  const selectedActor = useMemo(
    () => actors.find((item) => item.id === selectedActorId) || null,
    [actors, selectedActorId]
  )

  const selectedAIActor = useMemo(() => {
    if (!selectedActor || selectedActor.kind !== 'ai' || !selectedActor.aiInstanceId) return null
    return selectedActor
  }, [selectedActor])

  const selectedChatLog = useMemo(() => {
    if (!selectedAIActor?.aiInstanceId) return []
    return chatByAi[selectedAIActor.aiInstanceId] || []
  }, [chatByAi, selectedAIActor])

  const categoryStats = useMemo(() => {
    const grouped: Record<string, number> = {}
    for (const ai of roster) {
      const key = normalizeCategory(ai.category)
      grouped[key] = (grouped[key] || 0) + 1
    }
    return Object.entries(grouped).sort((a, b) => a[0].localeCompare(b[0]))
  }, [roster])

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
        appendWorldEvent(`map load failed: ${message}`)
      })
      .finally(() => setMapLoading(false))
  }, [appendWorldEvent])

  useEffect(() => {
    if (!stageHostRef.current || mapLoading) return

    let cancelled = false
    let engine: LivingWorldPhaserEngineInstance | null = null
    let syncTimer: number | null = null

    void (async () => {
      const module = await import('./runtime/livingWorldPhaserEngine')
      if (cancelled || !stageHostRef.current) return

      const LivingWorldPhaserEngineClass = module.LivingWorldPhaserEngine as LivingWorldPhaserEngineCtor
      engine = new LivingWorldPhaserEngineClass({
        mount: stageHostRef.current,
        manifest: mapManifest,
        onActorSelected: (actor) => {
          setSelectedActorId(actor?.id || null)
        },
        onWorldEvent: (text) => {
          appendWorldEvent(text)
        },
      })
      engineRef.current = engine

      syncTimer = window.setInterval(() => {
        const snapshots = engine?.getActorSnapshots() || []
        setActors(snapshots)
        if (!selectedActorIdRef.current && snapshots.length) {
          setSelectedActorId(snapshots[0]?.id || null)
        }
      }, 220)
    })()

    return () => {
      cancelled = true
      if (syncTimer !== null) {
        window.clearInterval(syncTimer)
      }
      engine?.destroy()
      engineRef.current = null
    }
  }, [appendWorldEvent, mapLoading, mapManifest])

  useEffect(() => {
    if (mapLoading) return
    engineRef.current?.setRoster(roster, connectedMode || 'ai_token')
  }, [connectedMode, mapLoading, roster])

  const applyConnectedActors = useCallback((token: string, mode: EntryMode, instances: PixelAIInstance[]) => {
    setAuthToken(token)
    setConnectedMode(mode)
    setConnectionError(null)
    setRoster(instances)
    setChatByAi({})
    setActors([])
    sessionsByAiRef.current = {}

    engineRef.current?.setRoster(instances, mode)

    const firstAi = instances[0]
    if (firstAi) {
      const snapshot = engineRef.current?.getActorByAiId(firstAi.ai_instance_id)
      setSelectedActorId(snapshot?.id || null)
    } else {
      setSelectedActorId(null)
    }

    appendWorldEvent(
      mode === 'account'
        ? `account login success: ${instances.length} AI joined world`
        : `AI token connected: ${instances.length} AI joined world`
    )
  }, [appendWorldEvent])

  const connectWithToken = useCallback(async (tokenRaw: string, mode: EntryMode, persistToken: boolean) => {
    const token = tokenRaw.trim()
    if (!token) {
      setConnectionError('token is empty.')
      return
    }

    setIsConnecting(true)
    setConnectionError(null)

    try {
      const instances = await fetchAccessibleAIInstances(token)
      if (!instances.length) {
        throw new Error('No accessible AI instances.')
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
      appendWorldEvent(`connect failed: ${message}`)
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
      appendWorldEvent(`login failed: ${message}`)
    } finally {
      setIsConnecting(false)
    }
  }, [appendWorldEvent, connectWithToken, email, password])

  const handleLoadSavedToken = useCallback(async () => {
    const stored = String(localStorage.getItem('kait_token') || '').trim()
    if (!stored) {
      setConnectionError('No saved token.')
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
    setChatByAi({})
    setStreamingAiId(null)
    sessionsByAiRef.current = {}

    engineRef.current?.setRoster([], 'ai_token')
    appendWorldEvent('Disconnected from living world.')
  }, [appendWorldEvent, connectedMode])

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
      engineRef.current?.setPlayerIntent({
        x: Math.max(-1, Math.min(1, x)),
        y: Math.max(-1, Math.min(1, y)),
      })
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
      engineRef.current?.setPlayerIntent({ x: 0, y: 0 })
    }
  }, [])

  const handleSendChat = useCallback(async (event: FormEvent) => {
    event.preventDefault()

    if (!authToken) {
      setConnectionError('Connect token/account first.')
      return
    }
    if (!selectedAIActor?.aiInstanceId) {
      setConnectionError('Select an AI actor first.')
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

    engineRef.current?.setChatting(aiId, true)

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
        if (bubbleChunk) {
          engineRef.current?.speakChunk(aiId, bubbleChunk)
        }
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
            const errorMessage = extractErrorMessage(streamEvent) || 'stream error'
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
              text: entry.text || (receivedText ? entry.text : 'non-text response'),
              streaming: false,
            }
          }),
        }
      })

      engineRef.current?.setChatting(aiId, false)
      appendWorldEvent(`${selectedAIActor.name} stream complete`)
    } catch (error) {
      if (isAbortError(error)) return
      const messageText = error instanceof Error ? error.message : String(error)
      if (flushTimerId !== null) {
        window.clearTimeout(flushTimerId)
        flushTimerId = null
      }
      setConnectionError(messageText)
      appendWorldEvent(`stream failed: ${messageText}`)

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

      engineRef.current?.setChatting(aiId, false)
    } finally {
      if (flushTimerId !== null) {
        window.clearTimeout(flushTimerId)
      }
      setStreamingAiId((current) => (current === aiId ? null : current))
      if (streamAbortRef.current === abortController) {
        streamAbortRef.current = null
      }
    }
  }, [appendWorldEvent, authToken, chatInput, selectedAIActor])

  useEffect(() => {
    return () => {
      streamAbortRef.current?.abort()
      engineRef.current?.destroy()
    }
  }, [])

  const selectedStatus = selectedActor && selectedActor.kind === 'ai'
    ? `F ${Math.round(selectedActor.needs.fatigue)} / T ${Math.round(selectedActor.needs.thirst)} / C ${Math.round(selectedActor.needs.focus)}`
    : 'Player controlled by keyboard'

  return (
    <div className="living-office">
      <header className="living-office__toolbar">
        <div className="living-office__headline">
          <p>Living World Runtime</p>
          <h1>Phaser + TypeScript Skeleton</h1>
          <small>Engine isolated from office-specific UI; map-driven simulation.</small>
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
      {mapError ? <p className="living-office__error">map warning: {mapError}</p> : null}

      <div className="living-office__shell">
        <section className="living-office__viewport-panel">
          <div className="living-office__viewport">
            <div
              className="living-office__stage"
              style={{
                width: `${mapManifest.dimensions.width * mapManifest.tile_size}px`,
                height: `${mapManifest.dimensions.height * mapManifest.tile_size}px`,
              }}
            >
              <div ref={stageHostRef} className="living-office__phaser-host" />
              {mapLoading ? <div className="living-office__overlay">map loading...</div> : null}
              {!actors.length && !mapLoading ? (
                <div className="living-office__overlay">Connect token/account to spawn AI.</div>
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
            <h2>Category Split</h2>
            {categoryStats.length === 0 ? (
              <p className="muted">Connect AI to see categories.</p>
            ) : (
              <div className="office-category-list">
                {categoryStats.map(([category, count]) => (
                  <button
                    key={category}
                    type="button"
                    onClick={() => {
                      const actor = actorsRef.current.find((item) => item.kind === 'ai' && item.category === category)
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
            <h2>Selection</h2>
            {selectedActor ? (
              <div className="office-details">
                <p><strong>{selectedActor.name}</strong> · {selectedActor.kind === 'player' ? 'Player' : formatCategory(selectedActor.category)}</p>
                <p>state: {selectedActor.mood}</p>
                <p>{selectedStatus}</p>
              </div>
            ) : (
              <p className="muted">Click an actor in the world.</p>
            )}
          </section>

          <section className="office-card office-card--chat">
            <h2>Character Talk</h2>
            {selectedAIActor ? (
              <p className="muted">target: {selectedAIActor.name}</p>
            ) : (
              <p className="muted">Select an AI actor first.</p>
            )}

            <div className="office-chat-feed">
              {selectedChatLog.length === 0 ? (
                <p className="muted">No conversation yet.</p>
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
                placeholder={selectedAIActor ? `${selectedAIActor.name}...` : 'AI select required'}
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
                <p className="muted">event waiting</p>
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
