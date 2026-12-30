/**
 * useSignalAnimation - 신호 흐름 애니메이션 훅
 * 
 * 실행 이벤트를 구독하여 엣지에 신호 펄스 애니메이션을 Apply합니다.
 */

import { useState, useEffect, useCallback, useRef } from 'react'
import type { SignalPulse, WireEdgeData } from '../types'

interface UseSignalAnimationOptions {
    /** 펄스 지속 시간 (ms) */
    pulseDuration?: number
    /** 동시 펄스 최대 개수 */
    maxConcurrentPulses?: number
}

interface UseSignalAnimationReturn {
    /** 엣지 상태 맵 (edgeId -> signalState) */
    edgeStates: Map<string, WireEdgeData['signalState']>
    /** 새 펄스 트리거 */
    triggerPulse: (edgeId: string, sourceId: string, targetId: string) => void
    /** 모든 펄스 Reset */
    clearPulses: () => void
}

export function useSignalAnimation(
    options: UseSignalAnimationOptions = {}
): UseSignalAnimationReturn {
    const {
        pulseDuration = 500,
        maxConcurrentPulses = 10,
    } = options

    const [edgeStates, setEdgeStates] = useState<Map<string, WireEdgeData['signalState']>>(new Map())

    const timersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set())

    // Cleanup timers on unmount
    useEffect(() => {
        return () => {
            timersRef.current.forEach(timer => clearTimeout(timer))
            timersRef.current.clear()
        }
    }, [])

    const pulseIdCounter = useRef(0)

    // 새 펄스 트리거
    const triggerPulse = useCallback((
        edgeId: string,
        sourceId: string,
        targetId: string
    ) => {
        const newPulse: SignalPulse = {
            id: `pulse-${++pulseIdCounter.current}`,
            edgeId,
            sourceNodeId: sourceId,
            targetNodeId: targetId,
            progress: 0,
            color: 'var(--accent-primary)',
        }



        // 엣지 상태를 'pulse'로 Settings
        setEdgeStates(prev => {
            const next = new Map(prev)
            next.set(edgeId, 'pulse')
            return next
        })

        // 펄스 Done 후 상태 업데이트
        const timer = setTimeout(() => {
            timersRef.current.delete(timer)
            setEdgeStates(prev => {
                const next = new Map(prev)
                next.set(edgeId, 'high') // 펄스 Done 후 'high' 상태 유지
                return next
            })
        }, pulseDuration)

        timersRef.current.add(timer)
    }, [pulseDuration, maxConcurrentPulses])

    // 모든 펄스 Reset
    const clearPulses = useCallback(() => {
        setEdgeStates(new Map())
    }, [])

    // 펄스 진행률 애니메이션 제거 (성능 이슈)
    // activePulses 상태는 SignalFlowCanvas에서 실제로 사용되지 않으므로 제거하거나 단순화


    return {
        triggerPulse,
        clearPulses,
        edgeStates,
    }
}

export default useSignalAnimation
