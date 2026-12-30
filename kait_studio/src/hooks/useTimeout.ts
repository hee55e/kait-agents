/**
 * Timer Cleanup Hooks
 *
 * setTimeout/setInterval을 안전하게 관리하는 커스텀 훅.
 * 컴포넌트 언마운트 시 자동으로 정리되어 메모리 누수를 방지합니다.
 *
 * Usage:
 * ```ts
 * // useTimeout - 일회성 타이머
 * const { set: setTimeout, clear: clearTimeout } = useTimeout()
 * setTimeout(() => console.log('delayed'), 1000)
 *
 * // useInterval - 반복 타이머
 * const { set: setInterval, clear: clearInterval } = useInterval()
 * setInterval(() => console.log('tick'), 1000)
 *
 * // useSafeCallback - 마운트 상태 Confirm 콜백
 * const safeCallback = useSafeCallback((value) => setState(value))
 * ```
 */

import { useCallback, useEffect, useRef, useState, MutableRefObject } from 'react'

// ============================================================
// Types & Interfaces
// ============================================================

/** Timer hook return type */
export interface TimerHookReturn {
  set: (callback: () => void, delay: number) => ReturnType<typeof setTimeout> | null
  clear: () => void
}

/** Interval hook return type */
export interface IntervalHookReturn {
  set: (callback: () => void, delay: number) => ReturnType<typeof setInterval> | null
  clear: () => void
}

/** Animation frame hook return type */
export interface AnimationFrameHookReturn {
  request: (callback: (time: number) => void) => number | null
  loop: (callback: (time: number) => void) => number | null
  cancel: () => void
}

/** Idle callback deadline */
export interface IdleDeadline {
  timeRemaining: () => number
  didTimeout: boolean
}

/** Idle callback hook return type */
export interface IdleCallbackHookReturn {
  request: (callback: (deadline: IdleDeadline) => void, options?: IdleRequestOptions) => number | ReturnType<typeof setTimeout> | null
  cancel: () => void
}

// ============================================================
// useMounted - 마운트 상태 추적
// ============================================================

/**
 * 컴포넌트 마운트 상태를 추적하는 훅
 */
export function useMounted(): MutableRefObject<boolean> {
  const mountedRef = useRef(false)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  return mountedRef
}

/**
 * 마운트된 상태에서만 실행되는 콜백 래퍼
 */
export function useSafeCallback<T extends (...args: unknown[]) => unknown>(
  callback: T
): (...args: Parameters<T>) => ReturnType<T> | undefined {
  const mountedRef = useMounted()

  return useCallback(
    (...args: Parameters<T>): ReturnType<T> | undefined => {
      if (mountedRef.current) {
        return callback(...args) as ReturnType<T>
      }
      return undefined
    },
    [callback, mountedRef]
  )
}

// ============================================================
// useTimeout - 안전한 setTimeout
// ============================================================

/**
 * 자동 정리되는 setTimeout 훅
 */
export function useTimeout(): TimerHookReturn {
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const callbackRef = useRef<(() => void) | null>(null)
  const mountedRef = useMounted()

  // 타이머 정리
  const clear = useCallback(() => {
    if (timeoutRef.current !== null) {
      clearTimeout(timeoutRef.current)
      timeoutRef.current = null
    }
  }, [])

  // 타이머 Settings
  const set = useCallback(
    (callback: () => void, delay: number): ReturnType<typeof setTimeout> | null => {
      // 기존 타이머 정리
      clear()

      callbackRef.current = callback
      timeoutRef.current = setTimeout(() => {
        timeoutRef.current = null
        // 마운트 상태 Confirm 후 콜백 실행
        if (mountedRef.current && callbackRef.current) {
          callbackRef.current()
        }
      }, delay)

      return timeoutRef.current
    },
    [clear, mountedRef]
  )

  // 언마운트 시 정리
  useEffect(() => {
    return () => {
      clear()
    }
  }, [clear])

  return { set, clear }
}

// ============================================================
// useInterval - 안전한 setInterval
// ============================================================

/**
 * 자동 정리되는 setInterval 훅
 */
export function useInterval(): IntervalHookReturn {
  const intervalRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const callbackRef = useRef<(() => void) | null>(null)
  const mountedRef = useMounted()

  // 인터벌 정리
  const clear = useCallback(() => {
    if (intervalRef.current !== null) {
      clearInterval(intervalRef.current)
      intervalRef.current = null
    }
  }, [])

  // 인터벌 Settings
  const set = useCallback(
    (callback: () => void, delay: number): ReturnType<typeof setInterval> | null => {
      // 기존 인터벌 정리
      clear()

      callbackRef.current = callback
      intervalRef.current = setInterval(() => {
        // 마운트 상태 Confirm 후 콜백 실행
        if (mountedRef.current && callbackRef.current) {
          callbackRef.current()
        }
      }, delay)

      return intervalRef.current
    },
    [clear, mountedRef]
  )

  // 언마운트 시 정리
  useEffect(() => {
    return () => {
      clear()
    }
  }, [clear])

  return { set, clear }
}

// ============================================================
// useDebounce - 디바운스 타이머
// ============================================================

/**
 * 디바운스된 값을 반환하는 훅
 *
 * @param value - 디바운스할 값
 * @param delay - 디바운스 딜레이 (ms)
 */
export function useDebounce<T>(value: T, delay: number): T {
  const [debouncedValue, setDebouncedValue] = useState<T>(value)
  const { set, clear } = useTimeout()

  useEffect(() => {
    set(() => setDebouncedValue(value), delay)
    return clear
  }, [value, delay, set, clear])

  return debouncedValue
}

/**
 * 디바운스된 콜백을 반환하는 훅
 *
 * @param callback - 디바운스할 콜백
 * @param delay - 디바운스 딜레이 (ms)
 */
export function useDebouncedCallback<T extends (...args: unknown[]) => unknown>(
  callback: T,
  delay: number
): (...args: Parameters<T>) => void {
  const { set } = useTimeout()
  const callbackRef = useRef<T>(callback)

  // 콜백 레퍼런스 업데이트
  useEffect(() => {
    callbackRef.current = callback
  }, [callback])

  return useCallback(
    (...args: Parameters<T>) => {
      set(() => callbackRef.current(...args), delay)
    },
    [delay, set]
  )
}

// ============================================================
// useThrottle - 스로틀 타이머
// ============================================================

/**
 * 스로틀된 콜백을 반환하는 훅
 *
 * @param callback - 스로틀할 콜백
 * @param delay - 스로틀 간격 (ms)
 */
export function useThrottledCallback<T extends (...args: unknown[]) => unknown>(
  callback: T,
  delay: number
): (...args: Parameters<T>) => void {
  const lastRun = useRef<number>(0)
  const pendingRef = useRef<Parameters<T> | null>(null)
  const { set, clear } = useTimeout()
  const callbackRef = useRef<T>(callback)
  const mountedRef = useMounted()

  useEffect(() => {
    callbackRef.current = callback
  }, [callback])

  useEffect(() => {
    return () => {
      clear()
    }
  }, [clear])

  return useCallback(
    (...args: Parameters<T>) => {
      const now = Date.now()
      const elapsed = now - lastRun.current

      if (elapsed >= delay) {
        lastRun.current = now
        callbackRef.current(...args)
      } else {
        // 마지막 호출을 딜레이 후 실행
        pendingRef.current = args
        set(() => {
          if (mountedRef.current && pendingRef.current) {
            lastRun.current = Date.now()
            callbackRef.current(...pendingRef.current)
            pendingRef.current = null
          }
        }, delay - elapsed)
      }
    },
    [delay, set, mountedRef]
  )
}

// ============================================================
// useAnimationFrame - 안전한 requestAnimationFrame
// ============================================================

/**
 * 자동 정리되는 requestAnimationFrame 훅
 */
export function useAnimationFrame(): AnimationFrameHookReturn {
  const frameRef = useRef<number | null>(null)
  const callbackRef = useRef<((time: number) => void) | null>(null)
  const mountedRef = useMounted()

  const cancel = useCallback(() => {
    if (frameRef.current !== null) {
      cancelAnimationFrame(frameRef.current)
      frameRef.current = null
    }
  }, [])

  const request = useCallback(
    (callback: (time: number) => void): number | null => {
      cancel()
      callbackRef.current = callback
      frameRef.current = requestAnimationFrame((time) => {
        frameRef.current = null
        if (mountedRef.current && callbackRef.current) {
          callbackRef.current(time)
        }
      })
      return frameRef.current
    },
    [cancel, mountedRef]
  )

  const loop = useCallback(
    (callback: (time: number) => void): number | null => {
      callbackRef.current = callback

      const tick = (time: number): void => {
        if (!mountedRef.current) return
        callbackRef.current?.(time)
        frameRef.current = requestAnimationFrame(tick)
      }

      frameRef.current = requestAnimationFrame(tick)
      return frameRef.current
    },
    [mountedRef]
  )

  useEffect(() => {
    return cancel
  }, [cancel])

  return { request, loop, cancel }
}

// ============================================================
// useIdleCallback - 안전한 requestIdleCallback
// ============================================================

/**
 * 자동 정리되는 requestIdleCallback 훅
 */
export function useIdleCallback(): IdleCallbackHookReturn {
  const idleRef = useRef<number | ReturnType<typeof setTimeout> | null>(null)
  const callbackRef = useRef<((deadline: IdleDeadline) => void) | null>(null)
  const mountedRef = useMounted()

  const cancel = useCallback(() => {
    if (idleRef.current !== null) {
      if (typeof cancelIdleCallback !== 'undefined') {
        cancelIdleCallback(idleRef.current as number)
      } else {
        clearTimeout(idleRef.current as ReturnType<typeof setTimeout>)
      }
      idleRef.current = null
    }
  }, [])

  const request = useCallback(
    (
      callback: (deadline: IdleDeadline) => void,
      options: IdleRequestOptions = {}
    ): number | ReturnType<typeof setTimeout> | null => {
      cancel()
      callbackRef.current = callback

      if (typeof requestIdleCallback !== 'undefined') {
        idleRef.current = requestIdleCallback((deadline) => {
          idleRef.current = null
          if (mountedRef.current && callbackRef.current) {
            callbackRef.current(deadline)
          }
        }, options)
      } else {
        // Fallback for browsers without requestIdleCallback
        idleRef.current = setTimeout(() => {
          idleRef.current = null
          if (mountedRef.current && callbackRef.current) {
            callbackRef.current({ timeRemaining: () => 50, didTimeout: false })
          }
        }, 0)
      }

      return idleRef.current
    },
    [cancel, mountedRef]
  )

  useEffect(() => {
    return cancel
  }, [cancel])

  return { request, cancel }
}
