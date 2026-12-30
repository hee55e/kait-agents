import { memo, useEffect, useMemo, useState } from 'react'
import LLMProcessor from './LLMProcessor'
import ToolProcessor from './ToolProcessor'
import APIProcessor from './APIProcessor'
import SystemOneProcessor from './SystemOneProcessor'
import UnknownProcessor from './UnknownProcessor'
import apiClient from '../../../api/client'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import type { ResponseSegments } from '../../../types/responseSegments'

/** Processor type */
type ProcessorType = 'llm' | 'tool' | 'api' | 'chain' | 'system_one'

const KNOWN_PROCESSOR_TYPES = new Set<ProcessorType>(['llm', 'tool', 'api', 'chain', 'system_one'])

function normalizeProcessorType(value: unknown): ProcessorType | undefined {
  const text = String(value || '').trim().toLowerCase()
  return KNOWN_PROCESSOR_TYPES.has(text as ProcessorType) ? (text as ProcessorType) : undefined
}

/** Processor node data */
interface ProcessorNodeData {
  processorType?: ProcessorType
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
  processorId?: string
  responseSegments?: ResponseSegments
  result?: unknown
  output?: unknown
}

/** Component props */
interface ProcessorNodeProps {
  data: ProcessorNodeData
  selected?: boolean
  id: string
}

/**
 * ProcessorNode - 프로세서 참조 노드 라우터
 *
 * processorType에 따라 적절한 컴포넌트로 분기
 * 새로운 프로세서 타입 Add시 여기에 등록
 *
 * 프로세서 타입:
 * - llm: LLM Unit (AI 모델 실행)
 * - tool: Tool Unit (UTCP 도구 실행)
 * - api: API Unit (외부 서비스 호출)
 * - chain: Chain Unit (순차 처리) - 추후 Add
 * - system_one: TypeSafe Choice/Score/Noul evaluation
 */
function ProcessorNode(props: ProcessorNodeProps) {
  const { processorType, processorId } = props.data
  const immediateType = normalizeProcessorType(processorType)
  const storeProcessorType = useGraphStoreContext((state) => {
    if (!processorId) return undefined
    const processor = (state as any).processors.find(
      (candidate: { processor_id?: string }) => candidate.processor_id === processorId
    )
    return normalizeProcessorType(processor?.processor_type)
  })
  const [resolvedProcessorType, setResolvedProcessorType] = useState<ProcessorType | undefined>(immediateType)

  useEffect(() => {
    setResolvedProcessorType(immediateType)
  }, [immediateType])

  useEffect(() => {
    if (storeProcessorType || immediateType || !processorId) return

    let cancelled = false
    apiClient
      .getProcessor(processorId)
      .then((processor) => {
        if (cancelled) return
        const nextType = normalizeProcessorType((processor as { processor_type?: unknown } | null)?.processor_type)
        if (nextType) setResolvedProcessorType(nextType)
      })
      .catch(() => {
        // Keep unknown rendering when processor metadata cannot be resolved.
      })

    return () => {
      cancelled = true
    }
  }, [immediateType, processorId, storeProcessorType])

  const effectiveType = storeProcessorType || resolvedProcessorType || immediateType
  const effectiveProps = useMemo<ProcessorNodeProps>(() => {
    if (!effectiveType || effectiveType === processorType) return props
    return {
      ...props,
      data: {
        ...props.data,
        processorType: effectiveType,
      },
    }
  }, [effectiveType, props, processorType])

  switch (effectiveType) {
    case 'llm':
      return <LLMProcessor {...effectiveProps} />
    case 'tool':
      return <ToolProcessor {...effectiveProps} />
    case 'api':
      return <APIProcessor {...effectiveProps} />
    case 'system_one':
      return <SystemOneProcessor {...effectiveProps} />
    default:
      // 알 수 없는 타입: 중립적인 스타일로 표시
      return <UnknownProcessor {...effectiveProps} />
  }
}

export default memo(ProcessorNode)
