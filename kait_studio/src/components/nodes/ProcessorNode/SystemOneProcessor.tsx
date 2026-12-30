import { memo, useEffect, useMemo, useState } from 'react'
import { Position } from '@xyflow/react'
import { Route, Zap } from 'lucide-react'
import clsx from 'clsx'

import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import apiClient from '../../../api/client'
import { useTranslation } from '../../../locales'
import DynamicHandle from '../DynamicHandle'
import { NodeEntryMark, NodeOutputModeBadge } from '../common/NodeMetaMarks'
import {
  normalizeSystemOneConfig,
  type SystemOneConfig,
} from '../../processors/systemOneConfig'

interface SystemOneProcessorData {
  label?: string
  isEntry?: boolean
  isTerminal?: boolean
  processorId?: string
  processorType?: string
}

interface SystemOneProcessorProps {
  data: SystemOneProcessorData
  selected?: boolean
  id: string
}

interface ProcessorSnapshot {
  processor_id: string
  name?: string
  config?: Record<string, unknown>
}

function SystemOneProcessor({ data, selected, id }: SystemOneProcessorProps) {
  const { t } = useTranslation()
  const [loadFailedFor, setLoadFailedFor] = useState<string | null>(null)
  const processors = useGraphStoreContext((state) => (state as any).processors) as ProcessorSnapshot[]
  const triggers = useGraphStoreContext((state) => (state as any).triggers) as Array<{ config?: { start_node_id?: string } }>
  const nodeStatus = useGraphStoreContext((state) => (state as any).nodeStatuses[id]) as string | undefined
  const [fetchedProcessor, setFetchedProcessor] = useState<{
    processorId: string
    processor: ProcessorSnapshot
  } | null>(null)
  const cachedProcessor = data.processorId
    ? processors.find((processor) => processor.processor_id === data.processorId) || null
    : null
  const processorData = cachedProcessor
    || (fetchedProcessor && fetchedProcessor.processorId === data.processorId
      ? fetchedProcessor.processor
      : null)

  useEffect(() => {
    if (!data.processorId || cachedProcessor) return
    const processorId = data.processorId
    let cancelled = false
    apiClient.getProcessor(processorId)
      .then((processor) => {
        if (!cancelled) {
          setFetchedProcessor({ processorId, processor: processor as ProcessorSnapshot })
        }
      })
      .catch(() => { if (!cancelled) setLoadFailedFor(processorId) })
    return () => { cancelled = true }
  }, [cachedProcessor, data.processorId])

  const config = useMemo<SystemOneConfig>(() => normalizeSystemOneConfig(processorData?.config ?? { questions: {} }), [processorData?.config])
  const nodeTriggers = triggers.filter((trigger) => trigger.config?.start_node_id === id)
  const displayName = processorData?.name || data.label || 'System One'
  const questionCounts = Object.values(config.questions).reduce((counts, question) => {
    counts[question.type] += 1
    return counts
  }, { choice: 0, score: 0, noul: 0 })

  return (
    <div className={clsx(
      'relative min-w-[230px] rounded-xl border bg-ide-panel shadow-lg transition-all',
      selected ? 'border-cyan-400/70 ring-2 ring-cyan-400/15' : 'border-ide-border',
      nodeStatus && `node-status--${nodeStatus}`,
    )}>
      <NodeEntryMark isEntry={data.isEntry} />
      <DynamicHandle type="target" position={Position.Top} nodeId={id} className="bg-cyan-400" />
      <DynamicHandle type="target" position={Position.Left} id="left" nodeId={id} className="bg-cyan-400" />

      <div className="flex items-center justify-between rounded-t-xl border-b border-ide-border bg-cyan-500/10 px-3 py-2">
        <div className="flex items-center gap-2 text-cyan-300"><Route size={14} /><span className="text-[10px] font-bold uppercase tracking-wider">System One</span></div>
        {nodeTriggers.length > 0 && <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-300"><Zap size={10} />{nodeTriggers.length}</span>}
      </div>

      <div className="space-y-3 p-3">
        <div>
          <div className="truncate text-sm font-semibold text-ide-text" title={displayName}>{displayName}</div>
          <div className="mt-1 font-mono text-[10px] text-ide-muted">{config.model} · {t(`processorEditor.systemOne.stateSources.${config.state_source}`)}</div>
        </div>

        <div className="grid grid-cols-3 gap-1.5">
          <span className="rounded-md border border-ide-border bg-ide-bg px-2 py-1 text-center text-[10px] text-ide-muted">Choice {questionCounts.choice}</span>
          <span className="rounded-md border border-ide-border bg-ide-bg px-2 py-1 text-center text-[10px] text-ide-muted">Score {questionCounts.score}</span>
          <span className="rounded-md border border-ide-border bg-ide-bg px-2 py-1 text-center text-[10px] text-ide-muted">Noul {questionCounts.noul}</span>
        </div>

        {loadFailedFor === data.processorId && !processorData && <p role="alert" className="text-xs text-[var(--status-danger-text)]">{t('processorEditor.systemOne.loadFailed')}</p>}
        <p className="text-[10px] text-ide-muted">{t('processorEditor.systemOne.resultLocation')}</p>
      </div>

      <NodeOutputModeBadge
        isTerminal={data.isTerminal}
        showLabel={false}
        placement="corner-bottom-right"
        className={clsx('proc-output-mode', data.isTerminal ? 'terminal' : 'ipc')}
        iconSize={10}
      />
      <DynamicHandle type="source" position={Position.Bottom} nodeId={id} className="bg-cyan-400" />
      <DynamicHandle type="source" position={Position.Right} id="right" nodeId={id} className="bg-cyan-400" />
    </div>
  )
}

export default memo(SystemOneProcessor)
