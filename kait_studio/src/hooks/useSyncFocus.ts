/**
 * useSyncFocus - Focus-aware 실시간 동기화 훅
 *
 * 컴포넌트가 포커스 상태를 EventBus에 등록하여
 * 해당 타겟의 이벤트가 우선적으로 처리되도록 합니다.
 *
 * Features:
 * - 컴포넌트 마운트 시 자동 포커스 등록
 * - 언마운트 시 자동 포커스 Clear
 * - 스로틀링 우회 (포커스된 타겟은 즉시 업데이트)
 *
 * Usage:
 * ```tsx
 * function GraphCanvas() {
 *   useSyncFocus('graph')  // 그래프가 보이는 동안 우선 업데이트
 *
 *   return <ReactFlow ... />
 * }
 *
 * function AssetGallery() {
 *   const { isFocused, setFocus, clearFocus } = useSyncFocus('gallery', { auto: false })
 *
 *   // 갤러리 모달이 열릴 때만 포커스
 *   useEffect(() => {
 *     if (isOpen) setFocus()
 *     else clearFocus()
 *   }, [isOpen])
 * }
 * ```
 */

import { useEffect, useCallback, useRef, useState } from 'react'
import { eventBus, SyncTarget, type SyncTargetType } from '../services/eventBus'

// ============================================================
// Types & Interfaces
// ============================================================

/** Sync event from EventBus */
export interface SyncEvent {
  action: string
  resource_id?: string
  resource_ids?: string[]
  data?: unknown
  eventType?: string
  timestamp?: string
  force?: boolean
  batchSize?: number
  target?: SyncTargetType
}

/** useSyncFocus options */
export interface UseSyncFocusOptions {
  auto?: boolean
  /**
   * Keep a reactive local `isFocused` state in the caller component.
   * Disable for surfaces that only need EventBus focus registration, because
   * the automatic focus effect would otherwise schedule an extra render of the
   * entire surface immediately after mount.
   */
  trackState?: boolean
}

/** useSyncFocus return type */
export interface UseSyncFocusReturn {
  isFocused: boolean
  setFocus: () => void
  clearFocus: () => void
}

/** useOptimisticSync return type */
export interface UseOptimisticSyncReturn {
  startOptimistic: (rollbackFn: () => void) => string
  commit: (id: string) => void
  rollback: (id: string) => void
}

// ============================================================
// Hook Implementations
// ============================================================

/**
 * Focus-aware 동기화 훅
 *
 * @param target - SyncTarget 값 (graph, gallery, file_tree 등)
 * @param options - 옵션
 * @returns { isFocused, setFocus, clearFocus }
 */
export function useSyncFocus(
  target: SyncTargetType,
  options: UseSyncFocusOptions = {}
): UseSyncFocusReturn {
  const { auto = true, trackState = true } = options

  const focusedRef = useRef(false)
  const [isFocused, setIsFocused] = useState(false)
  const mountedRef = useRef(false)
  const ownerRef = useRef(Symbol('sync-focus-owner'))
  const claimedTargetRef = useRef<SyncTargetType | null>(null)

  const releaseClaim = useCallback((claimTarget: SyncTargetType): void => {
    eventBus.clearFocus(claimTarget, ownerRef.current)
    if (claimedTargetRef.current === claimTarget) {
      claimedTargetRef.current = null
    }
  }, [])

  // 포커스 Settings
  const setFocus = useCallback(() => {
    if (!mountedRef.current) return
    const claimedTarget = claimedTargetRef.current
    if (claimedTarget && claimedTarget !== target) {
      releaseClaim(claimedTarget)
    }
    eventBus.setFocus(target, ownerRef.current)
    claimedTargetRef.current = target
    focusedRef.current = true
    if (trackState) {
      setIsFocused(true)
    }
  }, [releaseClaim, target, trackState])

  // 포커스 Clear
  const clearFocus = useCallback(() => {
    if (!mountedRef.current) return
    const claimedTarget = claimedTargetRef.current
    if (claimedTarget) {
      releaseClaim(claimedTarget)
    }
    focusedRef.current = false
    if (trackState) {
      setIsFocused(false)
    }
  }, [releaseClaim, trackState])

  // 자동 포커스 등록/Clear
  useEffect(() => {
    mountedRef.current = true

    if (auto) {
      setFocus()
    } else if (trackState) {
      setIsFocused(false)
    }

    return () => {
      mountedRef.current = false
      const claimedTarget = claimedTargetRef.current
      if (claimedTarget) {
        releaseClaim(claimedTarget)
      }
      focusedRef.current = false
    }
  }, [auto, releaseClaim, setFocus, trackState])

  return { isFocused: trackState ? isFocused : focusedRef.current, setFocus, clearFocus }
}

/**
 * 특정 타겟 구독 훅
 *
 * 컴포넌트가 특정 타겟의 이벤트를 직접 구독합니다.
 * Store sync 외에 컴포넌트 레벨에서 Add 처리가 필요할 때 사용.
 *
 * @param target - SyncTarget 값
 * @param callback - 이벤트 콜백
 * @param deps - 콜백 의존성
 */
export function useSyncSubscription(
  target: SyncTargetType,
  callback: (event: SyncEvent) => void,
  deps: unknown[] = []
): void {
  const callbackRef = useRef(callback)

  useEffect(() => {
    callbackRef.current = callback
  }, [callback])

  useEffect(() => {
    const handler = (event: SyncEvent): void => {
      callbackRef.current?.(event)
    }

    const unsubscribe = eventBus.subscribe(target, handler)

    return unsubscribe
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target, ...deps])
}

/**
 * 글로벌 이벤트 구독 훅
 *
 * 모든 타겟의 이벤트를 구독합니다.
 * 디버깅이나 로깅 목적으로 사용.
 *
 * @param callback - 이벤트 콜백 (event with target)
 */
export function useGlobalSyncSubscription(
  callback: (event: SyncEvent) => void
): void {
  const callbackRef = useRef(callback)

  useEffect(() => {
    callbackRef.current = callback
  }, [callback])

  useEffect(() => {
    const handler = (event: SyncEvent): void => {
      callbackRef.current?.(event)
    }

    const unsubscribe = eventBus.subscribeAll(handler)

    return unsubscribe
  }, [])
}

/**
 * Optimistic UI 헬퍼 훅
 *
 * Optimistic 업데이트 시작과 커밋/롤백을 관리합니다.
 *
 * Usage:
 * ```tsx
 * function EditableItem({ item, onSave }) {
 *   const { startOptimistic, commit, rollback } = useOptimisticSync()
 *
 *   const handleSave = async (newValue) => {
 *     const prevValue = item.value
 *     const rollbackId = startOptimistic(() => {
 *       // 롤백 로직: 이전 값으로 복원
 *       onLocalUpdate(prevValue)
 *     })
 *
 *     // Optimistic update
 *     onLocalUpdate(newValue)
 *
 *     try {
 *       await saveToServer(newValue)
 *       commit(rollbackId)  // Success 시 커밋
 *     } catch (err) {
 *       rollback(rollbackId)  // Failed 시 롤백
 *     }
 *   }
 * }
 * ```
 */
export function useOptimisticSync(): UseOptimisticSyncReturn {
  const activeRollbacks = useRef<Set<string>>(new Set())

  // 언마운트 시 모든 롤백 정리
  useEffect(() => {
    const currentRollbacks = activeRollbacks.current
    return () => {
      currentRollbacks.forEach((id) => {
        eventBus.commitOptimistic(id)  // 정리만 (롤백 X)
      })
      currentRollbacks.clear()
    }
  }, [])

  const startOptimistic = useCallback((rollbackFn: () => void): string => {
    const id = eventBus.startOptimistic(rollbackFn)
    activeRollbacks.current.add(id)
    return id
  }, [])

  const commit = useCallback((id: string): void => {
    eventBus.commitOptimistic(id)
    activeRollbacks.current.delete(id)
  }, [])

  const rollback = useCallback((id: string): void => {
    eventBus.rollbackOptimistic(id)
    activeRollbacks.current.delete(id)
  }, [])

  return { startOptimistic, commit, rollback }
}

/**
 * 연결 상태 Confirm 훅
 */
export function useSyncConnectionStatus(): boolean {
  const [isConnected, setIsConnected] = useState<boolean>(eventBus.isConnected())

  useEffect(() => {
    // 주기적으로 연결 상태 Confirm (간단한 폴링)
    const interval = setInterval(() => {
      setIsConnected(eventBus.isConnected())
    }, 5000)

    return () => clearInterval(interval)
  }, [])

  return isConnected
}

// SyncTarget 상수 re-export (편의성)
export { SyncTarget }
export type { SyncTargetType }

export default useSyncFocus
