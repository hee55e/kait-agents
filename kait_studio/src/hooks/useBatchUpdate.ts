/**
 * useBatchUpdate - SSE 이벤트 배치 업데이트 시스템
 *
 * 고빈도 이벤트(스트리밍 토큰, 실행 상태 등)를 배치로 모아서
 * 프레임당 한 번만 상태 업데이트를 수행하여 리렌더링을 최소화합니다.
 *
 * 원리:
 * 1. 이벤트가 들어오면 큐에 Save
 * 2. requestAnimationFrame으로 다음 프레임까지 대기
 * 3. 프레임에서 모든 이벤트를 한 번에 처리
 * 4. 단일 setState 호출로 리렌더링 최소화
 *
 * Usage:
 * ```ts
 * const { queueUpdate, flush } = useBatchUpdate(handleBatchEvents)
 *
 * // SSE 이벤트 수신 시
 * eventSource.onmessage = (e) => queueUpdate(JSON.parse(e.data))
 * ```
 */

import { useCallback, useEffect, useRef } from 'react'

// ============================================================
// Types & Interfaces
// ============================================================

/** Batch update options */
export interface BatchUpdateOptions {
  maxBatchSize?: number
  flushInterval?: number
  useRAF?: boolean
}

/** Batch update hook return type */
export interface BatchUpdateReturn<T> {
  queueUpdate: (event: T) => void
  flush: () => void
  clear: () => void
  getQueueLength: () => number
}

/** Stream buffer options */
export interface StreamBufferOptions {
  flushInterval?: number
  maxBufferSize?: number
}

/** Stream buffer hook return type */
export interface StreamBufferReturn {
  append: (token: string) => void
  flush: () => void
  clear: () => void
}

/** Aggregation rule */
export interface AggregationRule {
  accumulate?: string[]
  merge?: boolean
}

/** Aggregation rules map */
export interface AggregationRules {
  [eventType: string]: AggregationRule
}

/** Aggregated events map */
export interface AggregatedEvents<T> {
  [eventType: string]: T
}

/** Event aggregator hook return type */
export interface EventAggregatorReturn<T> {
  add: (type: string, event: T) => void
  flush: () => void
  clear: () => void
}

// ============================================================
// 배치 업데이트 상수
// ============================================================
const BATCH_INTERVAL_MS = 16 // ~60fps
const MAX_BATCH_SIZE = 100   // 단일 배치 최대 이벤트 수

// ============================================================
// useBatchUpdate Hook
// ============================================================

/**
 * 배치 업데이트 훅
 *
 * @param onBatch - 배치 이벤트 처리 콜백
 * @param options - 옵션
 */
export function useBatchUpdate<T>(
  onBatch: (events: T[]) => void,
  options: BatchUpdateOptions = {}
): BatchUpdateReturn<T> {
  const {
    maxBatchSize = MAX_BATCH_SIZE,
    flushInterval = BATCH_INTERVAL_MS,
    useRAF = true,
  } = options

  const queueRef = useRef<T[]>([])
  const rafRef = useRef<number | null>(null)
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)
  const onBatchRef = useRef(onBatch)

  // 콜백 레퍼런스 업데이트
  useEffect(() => {
    onBatchRef.current = onBatch
  }, [onBatch])

  // 언마운트 시 정리
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (rafRef.current) cancelAnimationFrame(rafRef.current)
      if (timeoutRef.current) clearTimeout(timeoutRef.current)
    }
  }, [])

  // 배치 플러시
  const flush = useCallback(() => {
    if (!mountedRef.current || queueRef.current.length === 0) return

    const events = queueRef.current
    queueRef.current = []

    // 한 번에 처리
    try {
      onBatchRef.current(events)
    } catch (err) {
      console.error('[BatchUpdate] Batch handler error:', err)
    }
  }, [])

  // 스케줄링된 플러시
  const scheduleFlush = useCallback(() => {
    if (rafRef.current || timeoutRef.current) return

    if (useRAF && typeof requestAnimationFrame !== 'undefined') {
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null
        flush()
      })
    } else {
      timeoutRef.current = setTimeout(() => {
        timeoutRef.current = null
        flush()
      }, flushInterval)
    }
  }, [flush, flushInterval, useRAF])

  // 이벤트 큐잉
  const queueUpdate = useCallback(
    (event: T) => {
      if (!mountedRef.current) return

      queueRef.current.push(event)

      // 최대 배치 크기 도달 시 즉시 플러시
      if (queueRef.current.length >= maxBatchSize) {
        if (rafRef.current) cancelAnimationFrame(rafRef.current)
        if (timeoutRef.current) clearTimeout(timeoutRef.current)
        rafRef.current = null
        timeoutRef.current = null
        flush()
      } else {
        scheduleFlush()
      }
    },
    [flush, maxBatchSize, scheduleFlush]
  )

  // 큐 Reset (스트림 중단 시 사용)
  const clear = useCallback(() => {
    queueRef.current = []
    if (rafRef.current) cancelAnimationFrame(rafRef.current)
    if (timeoutRef.current) clearTimeout(timeoutRef.current)
    rafRef.current = null
    timeoutRef.current = null
  }, [])

  return {
    queueUpdate,
    flush,
    clear,
    getQueueLength: () => queueRef.current.length,
  }
}

// ============================================================
// useStreamBuffer - 스트리밍 토큰 버퍼링
// ============================================================

/**
 * 스트리밍 토큰을 버퍼링하는 훅
 *
 * 토큰을 모아서 일정 간격으로 한 번에 Add합니다.
 * 타이핑 효과를 유지하면서 렌더링 성능을 개선합니다.
 *
 * @param onContent - 콘텐츠 업데이트 콜백
 * @param options - 옵션
 */
export function useStreamBuffer(
  onContent: (content: string) => void,
  options: StreamBufferOptions = {}
): StreamBufferReturn {
  const {
    flushInterval = 50,  // 50ms마다 플러시 (타이핑 효과 유지)
    maxBufferSize = 500, // 최대 500자까지 버퍼링
  } = options

  const bufferRef = useRef('')
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)
  const onContentRef = useRef(onContent)

  useEffect(() => {
    onContentRef.current = onContent
  }, [onContent])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (timeoutRef.current) clearTimeout(timeoutRef.current)
    }
  }, [])

  const flush = useCallback(() => {
    if (!mountedRef.current || !bufferRef.current) return

    const content = bufferRef.current
    bufferRef.current = ''
    timeoutRef.current = null

    try {
      onContentRef.current(content)
    } catch (err) {
      console.error('[StreamBuffer] Flush error:', err)
    }
  }, [])

  const append = useCallback(
    (token: string) => {
      if (!mountedRef.current) return

      bufferRef.current += token

      // 버퍼 크기 초과 시 즉시 플러시
      if (bufferRef.current.length >= maxBufferSize) {
        if (timeoutRef.current) clearTimeout(timeoutRef.current)
        timeoutRef.current = null
        flush()
        return
      }

      // 다음 플러시 스케줄
      if (!timeoutRef.current) {
        timeoutRef.current = setTimeout(flush, flushInterval)
      }
    },
    [flush, flushInterval, maxBufferSize]
  )

  const clear = useCallback(() => {
    bufferRef.current = ''
    if (timeoutRef.current) clearTimeout(timeoutRef.current)
    timeoutRef.current = null
  }, [])

  return { append, flush, clear }
}

// ============================================================
// useEventAggregator - 이벤트 타입별 집계
// ============================================================

/**
 * 이벤트를 타입별로 집계하는 훅
 *
 * 동일 타입의 이벤트가 연속으로 들어오면 마지막 것만 처리하거나
 * 특정 필드를 누적합니다.
 *
 * @param onAggregate - 집계된 이벤트 처리 콜백
 * @param rules - 타입별 집계 규칙
 */
export function useEventAggregator<T extends Record<string, unknown>>(
  onAggregate: (aggregated: AggregatedEvents<T>) => void,
  rules: AggregationRules = {}
): EventAggregatorReturn<T> {
  const aggregateRef = useRef<AggregatedEvents<T>>({})
  const rafRef = useRef<number | null>(null)
  const mountedRef = useRef(true)
  const onAggregateRef = useRef(onAggregate)

  useEffect(() => {
    onAggregateRef.current = onAggregate
  }, [onAggregate])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (rafRef.current) cancelAnimationFrame(rafRef.current)
    }
  }, [])

  const flush = useCallback(() => {
    if (!mountedRef.current) return

    const events = aggregateRef.current
    aggregateRef.current = {}
    rafRef.current = null

    if (Object.keys(events).length === 0) return

    try {
      onAggregateRef.current(events)
    } catch (err) {
      console.error('[EventAggregator] Aggregate error:', err)
    }
  }, [])

  const add = useCallback(
    (type: string, event: T) => {
      if (!mountedRef.current) return

      const rule = rules[type]

      if (rule?.accumulate) {
        // 누적 규칙: 특정 필드 누적
        if (!aggregateRef.current[type]) {
          aggregateRef.current[type] = { ...event }
        } else {
          const acc = aggregateRef.current[type] as Record<string, unknown>
          for (const field of rule.accumulate) {
            const eventValue = event[field]
            if (typeof eventValue === 'string') {
              acc[field] = ((acc[field] as string) || '') + eventValue
            } else if (typeof eventValue === 'number') {
              acc[field] = ((acc[field] as number) || 0) + eventValue
            }
          }
        }
      } else if (rule?.merge) {
        // 병합 규칙: 객체 병합
        aggregateRef.current[type] = {
          ...(aggregateRef.current[type] || {}),
          ...event,
        } as T
      } else {
        // 기본: 마지막 이벤트로 Overwrite
        aggregateRef.current[type] = event
      }

      // 다음 프레임에서 플러시
      if (!rafRef.current) {
        rafRef.current = requestAnimationFrame(flush)
      }
    },
    [rules, flush]
  )

  const clear = useCallback(() => {
    aggregateRef.current = {}
    if (rafRef.current) cancelAnimationFrame(rafRef.current)
    rafRef.current = null
  }, [])

  return { add, flush, clear }
}

// ============================================================
// createBatchProcessor - 배치 프로세서 팩토리
// ============================================================

/** Batch processor options */
export interface BatchProcessorOptions {
  maxBatchSize?: number
  flushInterval?: number
}

/**
 * 배치 프로세서 Create (클래스 기반, 컴포넌트 외부에서 사용)
 */
export class BatchProcessor<T> {
  private onBatch: ((events: T[]) => void) | null
  private maxBatchSize: number
  private flushInterval: number
  private queue: T[]
  private rafId: number | null
  private timeoutId: ReturnType<typeof setTimeout> | null

  constructor(onBatch: (events: T[]) => void, options: BatchProcessorOptions = {}) {
    this.onBatch = onBatch
    this.maxBatchSize = options.maxBatchSize || 100
    this.flushInterval = options.flushInterval || 16
    this.queue = []
    this.rafId = null
    this.timeoutId = null
  }

  queueUpdate(event: T): void {
    this.queue.push(event)

    if (this.queue.length >= this.maxBatchSize) {
      this.flush()
      return
    }

    if (!this.rafId && !this.timeoutId) {
      if (typeof requestAnimationFrame !== 'undefined') {
        this.rafId = requestAnimationFrame(() => {
          this.rafId = null
          this.flush()
        })
      } else {
        this.timeoutId = setTimeout(() => {
          this.timeoutId = null
          this.flush()
        }, this.flushInterval)
      }
    }
  }

  flush(): void {
    if (this.queue.length === 0) return

    const events = this.queue
    this.queue = []

    try {
      this.onBatch?.(events)
    } catch (err) {
      console.error('[BatchProcessor] Batch error:', err)
    }
  }

  clear(): void {
    this.queue = []
    if (this.rafId) cancelAnimationFrame(this.rafId)
    if (this.timeoutId) clearTimeout(this.timeoutId)
    this.rafId = null
    this.timeoutId = null
  }

  destroy(): void {
    this.clear()
    this.onBatch = null
  }
}
