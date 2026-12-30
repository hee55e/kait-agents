import { telemetry } from './telemetry'
import {
  EVENT_TO_TARGET_MAP,
  SyncAction,
  SyncTarget,
  type EventBusStats,
  type EventSubscriber,
  type GlobalEventSubscriber,
  type RealtimeAlert,
  type RealtimeAlertSubscriber,
  type RealtimeTransport,
  type RollbackFunction,
  type SSEEventData,
  type SSEEventPayload,
  type SyncActionType,
  type SyncEvent,
  type SyncTargetType,
} from './eventBus.contracts'
import {
  normalizeAction,
  resolveResourceIdForTarget,
} from './eventBus.resourceResolution'
import {
  REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS,
  REALTIME_ACTIVITY_GENERAL_DEDUPE_WINDOW_MS,
} from './realtimeActivity.contracts'
import {
  asRealtimeRecord,
  buildAlertDedupeKey,
  isCompletionEventLike,
} from './realtimeActivity.identity'
import {
  isDurableTransitionScopedHitlEvent,
  resolveDurableTransitionWatermark,
  validateDurableTransitionEvidence,
} from './durableTransitionEvidence'

const VIEWPORT_LIFECYCLE_DELIVERY_DEDUPE_WINDOW_MS = 1500
const MAX_RECENT_VIEWPORT_LIFECYCLE_DELIVERIES = 1000
const LEGACY_FOCUS_OWNER = Symbol('legacy-focus-owner')

type FocusOwner = object | symbol | string
const VIEWPORT_LIFECYCLE_EVENT_TYPES = new Set([
  'viewport_session_created',
  'viewport_session_closed',
])

export class UniversalEventBus {
  private subscribers: Map<SyncTargetType, Set<EventSubscriber>>
  private globalSubscribers: Set<GlobalEventSubscriber>
  private alertSubscribers: Set<RealtimeAlertSubscriber>
  private focusOwnersByTarget: Map<SyncTargetType, Set<FocusOwner>>
  private activeResourceByTarget: Map<SyncTargetType, string>
  private eventQueue: Map<SyncTargetType, SyncEvent[]>
  private flushScheduled: boolean
  private flushFrame: number | null
  private throttleIntervals: Map<SyncTargetType, number>
  private throttleFlushTimers: Map<SyncTargetType, ReturnType<typeof setTimeout>>
  private lastEmitTime: Map<SyncTargetType, number>
  private pendingThrottled: Map<SyncTargetType, SyncEvent>
  private rollbackStack: Map<string, RollbackFunction>
  private unreadAlertCountByTarget: Map<SyncTargetType, number>
  private recentAlertByDedupeKey: Map<string, number>
  private recentViewportLifecycleDeliveryByKey: Map<string, number>
  private ignoredAlertEventTypes: Set<string>
  private connected: boolean
  private reconnectAttempts: number
  private maxReconnectAttempts: number
  private reconnectDelay: number
  private debug: boolean

  constructor() {
    this.subscribers = new Map()
    this.globalSubscribers = new Set()
    this.alertSubscribers = new Set()
    this.focusOwnersByTarget = new Map()
    this.activeResourceByTarget = new Map()
    this.eventQueue = new Map()
    this.flushScheduled = false
    this.flushFrame = null
    this.throttleIntervals = new Map()
    this.throttleFlushTimers = new Map()
    this.lastEmitTime = new Map()
    this.pendingThrottled = new Map()
    this.rollbackStack = new Map()
    this.unreadAlertCountByTarget = new Map()
    this.recentAlertByDedupeKey = new Map()
    this.recentViewportLifecycleDeliveryByKey = new Map()
    this.ignoredAlertEventTypes = new Set(['connected', 'heartbeat', 'state_update'])
    this.connected = false
    this.reconnectAttempts = 0
    this.maxReconnectAttempts = 5
    this.reconnectDelay = 1000
    this.debug = process.env.NODE_ENV === 'development'

    this.setThrottleInterval(SyncTarget.TERMINAL, 100)
    this.setThrottleInterval(SyncTarget.GRAPH, 50)
    this.setThrottleInterval(SyncTarget.FILE_TREE, 200)
  }

  subscribe(target: SyncTargetType, callback: EventSubscriber): () => void {
    if (!this.subscribers.has(target)) {
      this.subscribers.set(target, new Set())
    }
    this.subscribers.get(target)!.add(callback)

    if (this.debug) {
      console.log(`[EventBus] Subscribed to: ${target}`)
    }

    return () => this.unsubscribe(target, callback)
  }

  unsubscribe(target: SyncTargetType, callback: EventSubscriber): void {
    const subs = this.subscribers.get(target)
    if (subs) {
      subs.delete(callback)
      if (subs.size === 0) {
        this.subscribers.delete(target)
      }
    }
  }

  subscribeAll(callback: GlobalEventSubscriber): () => void {
    this.globalSubscribers.add(callback)
    return () => this.globalSubscribers.delete(callback)
  }

  subscribeAlerts(callback: RealtimeAlertSubscriber): () => void {
    this.alertSubscribers.add(callback)
    return () => this.alertSubscribers.delete(callback)
  }

  setFocus(target: SyncTargetType, owner: FocusOwner = LEGACY_FOCUS_OWNER): void {
    const owners = this.focusOwnersByTarget.get(target) ?? new Set<FocusOwner>()
    owners.add(owner)
    this.focusOwnersByTarget.set(target, owners)
  }

  clearFocus(target: SyncTargetType, owner: FocusOwner = LEGACY_FOCUS_OWNER): void {
    const owners = this.focusOwnersByTarget.get(target)
    if (!owners) return

    owners.delete(owner)
    if (owners.size === 0) {
      this.focusOwnersByTarget.delete(target)
    }
  }

  isFocused(target: SyncTargetType): boolean {
    return this.focusOwnersByTarget.has(target)
  }

  setActiveResource(target: SyncTargetType, resourceId: string | null | undefined): void {
    if (!resourceId) {
      this.activeResourceByTarget.delete(target)
      return
    }
    this.activeResourceByTarget.set(target, resourceId)
  }

  clearActiveResource(target: SyncTargetType): void {
    this.activeResourceByTarget.delete(target)
  }

  setThrottleInterval(target: SyncTargetType, ms: number): void {
    this.throttleIntervals.set(target, ms)
  }

  private shouldThrottle(target: SyncTargetType): boolean {
    const interval = this.throttleIntervals.get(target)
    if (!interval) return false

    const lastTime = this.lastEmitTime.get(target) || 0
    const now = Date.now()
    if (now - lastTime < interval) {
      return true
    }

    this.lastEmitTime.set(target, now)
    return false
  }

  emit(target: SyncTargetType, event: SyncEvent): void {
    if (!this.isFocused(target) && this.shouldThrottle(target)) {
      this.pendingThrottled.set(target, event)
      this.scheduleThrottledFlush(target)
      return
    }

    this.dispatchToSubscribers(target, event)
  }

  private dispatchToSubscribers(target: SyncTargetType, event: SyncEvent): void {
    telemetry.trackEvent(event.transport === 'websocket' ? 'ws' : 'sse')

    const subs = this.subscribers.get(target)
    if (subs) {
      subs.forEach((callback) => {
        try {
          callback(event)
        } catch (error) {
          console.error(`[EventBus] Subscriber error for ${target}:`, error)
        }
      })
    }

    this.globalSubscribers.forEach((callback) => {
      try {
        callback({ target, ...event })
      } catch (error) {
        console.error('[EventBus] Global subscriber error:', error)
      }
    })

    this.emitRealtimeAlertIfNeeded(target, event)

    if (this.debug) {
      console.log(`[EventBus] ${target}:`, event.action, event.resource_id || '')
    }
  }

  private scheduleThrottledFlush(target: SyncTargetType): void {
    if (this.throttleFlushTimers.has(target)) return

    const interval = this.throttleIntervals.get(target) || 100
    const elapsed = Date.now() - (this.lastEmitTime.get(target) || 0)
    const delay = Math.max(0, interval - elapsed)
    const timer = setTimeout(() => {
      this.throttleFlushTimers.delete(target)
      const event = this.pendingThrottled.get(target)
      if (event) {
        this.pendingThrottled.delete(target)
        this.lastEmitTime.set(target, Date.now())
        this.dispatchToSubscribers(target, event)
      }
    }, delay)
    this.throttleFlushTimers.set(target, timer)
  }

  private shouldSuppressViewportLifecycleDelivery(
    eventType: string,
    data: SSEEventData | undefined
  ): boolean {
    if (!VIEWPORT_LIFECYCLE_EVENT_TYPES.has(eventType)) return false
    const sessionId = typeof data?.session_id === 'string' ? data.session_id.trim() : ''
    if (!sessionId) return false

    const now = Date.now()
    const dedupeKey = `${eventType}:${sessionId}`
    const previous = this.recentViewportLifecycleDeliveryByKey.get(dedupeKey)
    if (previous !== undefined && now - previous < VIEWPORT_LIFECYCLE_DELIVERY_DEDUPE_WINDOW_MS) {
      return true
    }

    this.recentViewportLifecycleDeliveryByKey.set(dedupeKey, now)
    if (this.recentViewportLifecycleDeliveryByKey.size > MAX_RECENT_VIEWPORT_LIFECYCLE_DELIVERIES) {
      for (const [key, timestamp] of this.recentViewportLifecycleDeliveryByKey.entries()) {
        if (now - timestamp >= VIEWPORT_LIFECYCLE_DELIVERY_DEDUPE_WINDOW_MS * 2) {
          this.recentViewportLifecycleDeliveryByKey.delete(key)
        }
      }

      while (this.recentViewportLifecycleDeliveryByKey.size > MAX_RECENT_VIEWPORT_LIFECYCLE_DELIVERIES) {
        const oldestKey = this.recentViewportLifecycleDeliveryByKey.keys().next().value
        if (typeof oldestKey !== 'string') break
        this.recentViewportLifecycleDeliveryByKey.delete(oldestKey)
      }
    }
    return false
  }

  processRealtimeEvent(event: SSEEventPayload, transport: RealtimeTransport = 'sse'): void {
    const eventType = event?.event || event?.type
    if (!eventType) return

    const data = event.data as SSEEventData | undefined
    if (isDurableTransitionScopedHitlEvent(eventType)) {
      const hitlEvidence = validateDurableTransitionEvidence(data, {
        purpose: 'hitl',
        executionId: data?.execution_id,
        sessionId: data?.session_id,
        turnId: data?.turn_id,
        journalWatermark: resolveDurableTransitionWatermark(data),
      })
      if (!hitlEvidence.accepted) return
    }
    if (this.shouldSuppressViewportLifecycleDelivery(eventType, data)) return

    const target = EVENT_TO_TARGET_MAP[eventType]
    if (target) {
      const action = normalizeAction(data?.action) || this.extractAction(eventType)
      const timestamp =
        (typeof data?.timestamp === 'string' && data.timestamp) ||
        (typeof event.timestamp === 'string' && event.timestamp) ||
        new Date().toISOString()
      this.emit(target, {
        action,
        resource_id: resolveResourceIdForTarget(eventType, data, target),
        data,
        eventType,
        timestamp,
        transport,
      })
    }

    if (eventType === 'state_update') {
      if (data?.target) {
        const action = normalizeAction(data.action) || SyncAction.REFRESH
        const timestamp =
          (typeof data?.timestamp === 'string' && data.timestamp) ||
          (typeof event.timestamp === 'string' && event.timestamp) ||
          new Date().toISOString()
        this.emit(data.target, {
          action,
          resource_id: resolveResourceIdForTarget(eventType, data, data.target),
          data,
          eventType,
          timestamp,
          transport,
        })
      }
    }
  }

  processSSEEvent(event: SSEEventPayload): void {
    this.processRealtimeEvent(event, 'sse')
  }

  processWebSocketEvent(event: SSEEventPayload): void {
    this.processRealtimeEvent(event, 'websocket')
  }

  processWebhookEvent(event: SSEEventPayload): void {
    this.processRealtimeEvent(event, 'webhook')
  }

  private extractAction(eventType: string): SyncActionType {
    if (eventType.includes('connected') || eventType.includes('disconnected')) {
      return SyncAction.UPDATED
    }
    if (eventType.includes('created') || eventType.includes('added')) {
      return SyncAction.CREATED
    }
    if (eventType.includes('updated') || eventType.includes('changed')) {
      return SyncAction.UPDATED
    }
    if (eventType.includes('deleted') || eventType.includes('removed')) {
      return SyncAction.DELETED
    }
    return SyncAction.REFRESH
  }

  private extractResourceId(event: SyncEvent): string | undefined {
    if (event.resource_id) return event.resource_id
    const target = EVENT_TO_TARGET_MAP[event.eventType] || event.data?.target
    return resolveResourceIdForTarget(event.eventType, event.data, target)
  }

  private shouldSuppressAlert(
    dedupeKey: string,
    dedupeWindowMs: number
  ): boolean {
    const now = Date.now()
    const previous = this.recentAlertByDedupeKey.get(dedupeKey) || 0
    if (now - previous < dedupeWindowMs) return true

    this.recentAlertByDedupeKey.set(dedupeKey, now)
    if (this.recentAlertByDedupeKey.size > 1000) {
      for (const [key, timestamp] of this.recentAlertByDedupeKey.entries()) {
        if (now - timestamp > dedupeWindowMs * 2) {
          this.recentAlertByDedupeKey.delete(key)
        }
      }
    }
    return false
  }

  private emitRealtimeAlertIfNeeded(target: SyncTargetType, event: SyncEvent): void {
    if (this.alertSubscribers.size === 0) return
    if (this.ignoredAlertEventTypes.has(event.eventType)) return
    if (
      event.action !== SyncAction.CREATED &&
      event.action !== SyncAction.UPDATED &&
      event.action !== SyncAction.DELETED
    ) {
      return
    }

    const isFocusedTarget = this.isFocused(target)
    const activeResourceId = this.activeResourceByTarget.get(target)
    const eventResourceId = this.extractResourceId(event)

    let reason: RealtimeAlert['reason'] | null = null
    if (isFocusedTarget) {
      if (activeResourceId && eventResourceId && activeResourceId !== eventResourceId) {
        reason = 'inactive_resource'
      }
    } else {
      reason = 'unfocused_target'
    }

    if (!reason) return

    const data = asRealtimeRecord(event.data)
    const dedupeKey = buildAlertDedupeKey({
      target,
      eventType: event.eventType,
      action: event.action,
      reason,
      resourceId: eventResourceId,
      data,
    })
    const dedupeWindowMs = isCompletionEventLike(event.eventType, data)
      ? REALTIME_ACTIVITY_COMPLETION_DEDUPE_WINDOW_MS
      : REALTIME_ACTIVITY_GENERAL_DEDUPE_WINDOW_MS
    if (this.shouldSuppressAlert(dedupeKey, dedupeWindowMs)) return

    const alert: RealtimeAlert = {
      id: `rt_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`,
      target,
      eventType: event.eventType,
      action: event.action,
      resourceId: eventResourceId,
      data: event.data,
      timestamp: event.timestamp || new Date().toISOString(),
      reason,
      transport: event.transport || 'sse',
    }

    this.unreadAlertCountByTarget.set(target, (this.unreadAlertCountByTarget.get(target) || 0) + 1)
    this.alertSubscribers.forEach((callback) => {
      try {
        callback(alert)
      } catch (error) {
        console.error('[EventBus] Alert subscriber error:', error)
      }
    })
  }

  startOptimistic(rollbackFn: RollbackFunction): string {
    const id = `opt_${Date.now()}_${Math.random().toString(36).slice(2)}`
    this.rollbackStack.set(id, rollbackFn)
    return id
  }

  commitOptimistic(id: string): void {
    this.rollbackStack.delete(id)
  }

  rollbackOptimistic(id: string): void {
    const rollbackFn = this.rollbackStack.get(id)
    if (rollbackFn) {
      try {
        rollbackFn()
      } catch (error) {
        console.error('[EventBus] Rollback error:', error)
      }
      this.rollbackStack.delete(id)
    }
  }

  queueEvent(target: SyncTargetType, event: SyncEvent): void {
    if (!this.eventQueue.has(target)) {
      this.eventQueue.set(target, [])
    }
    this.eventQueue.get(target)!.push(event)
    this.scheduleFlush()
  }

  private scheduleFlush(): void {
    if (this.flushScheduled) return

    this.flushScheduled = true
    this.flushFrame = requestAnimationFrame(() => {
      this.flushFrame = null
      this.flushScheduled = false
      this.flushEventQueue()
    })
  }

  dispose(): void {
    this.throttleFlushTimers.forEach((timer) => clearTimeout(timer))
    this.throttleFlushTimers.clear()
    this.pendingThrottled.clear()

    this.recentViewportLifecycleDeliveryByKey.clear()

    if (this.flushFrame !== null) {
      cancelAnimationFrame(this.flushFrame)
      this.flushFrame = null
    }
    this.flushScheduled = false
    this.eventQueue.clear()
  }

  private flushEventQueue(): void {
    const focusedTargets = Array.from(this.focusOwnersByTarget.keys())
    const otherTargets = Array.from(this.eventQueue.keys()).filter(
      (target) => !focusedTargets.includes(target)
    )

    for (const target of focusedTargets) {
      const events = this.eventQueue.get(target)
      if (events && events.length > 0) {
        const mergedEvent = this.mergeEvents(events)
        this.dispatchToSubscribers(target, mergedEvent)
        this.eventQueue.delete(target)
      }
    }

    for (const target of otherTargets) {
      const events = this.eventQueue.get(target)
      if (events && events.length > 0) {
        const mergedEvent = this.mergeEvents(events)
        this.dispatchToSubscribers(target, mergedEvent)
        this.eventQueue.delete(target)
      }
    }
  }

  private mergeEvents(events: SyncEvent[]): SyncEvent {
    if (events.length === 1) return events[0]

    const last = events[events.length - 1]
    const resourceIds = [...new Set(events.map((event) => event.resource_id).filter(Boolean) as string[])]

    return {
      ...last,
      action: SyncAction.REFRESH,
      resource_ids: resourceIds,
      batchSize: events.length,
    }
  }

  markAlertsRead(target?: SyncTargetType): void {
    if (target) {
      this.unreadAlertCountByTarget.delete(target)
      return
    }
    this.unreadAlertCountByTarget.clear()
  }

  getUnreadAlerts(): Array<{ target: SyncTargetType; count: number }> {
    return Array.from(this.unreadAlertCountByTarget.entries()).map(([target, count]) => ({ target, count }))
  }

  forceRefresh(target: SyncTargetType): void {
    this.emit(target, {
      action: SyncAction.REFRESH,
      eventType: 'force_refresh',
      timestamp: new Date().toISOString(),
      force: true,
    })
  }

  forceRefreshAll(): void {
    Object.values(SyncTarget).forEach((target) => {
      this.forceRefresh(target)
    })
  }

  isConnected(): boolean {
    return this.connected
  }

  setConnected(connected: boolean, options: { silent?: boolean } = {}): void {
    const didChange = this.connected !== connected
    this.connected = connected

    if (!connected && didChange && !options.silent && this.debug) {
      console.warn('[EventBus] Disconnected from server')
    }
  }

  setDebug(enabled: boolean): void {
    this.debug = enabled
  }

  getStats(): EventBusStats {
    return {
      subscriberCount: Array.from(this.subscribers.values()).reduce(
        (sum, set) => sum + set.size,
        0
      ),
      globalSubscriberCount: this.globalSubscribers.size,
      focusedTargets: Array.from(this.focusOwnersByTarget.keys()),
      pendingEvents: Array.from(this.eventQueue.entries()).map(
        ([target, events]) => ({ target, count: events.length })
      ),
      rollbackStackSize: this.rollbackStack.size,
      unreadAlerts: this.getUnreadAlerts(),
    }
  }
}
