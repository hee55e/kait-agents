import React, { useState, useEffect, useRef, useMemo, memo, useCallback } from 'react'
import { Play, Pause, Trash2, ChevronRight, ChevronDown } from 'lucide-react'
import { IconButton } from '../../ui/Button'
import { mergeStreamingText } from '../../chat/utils/textMerger'
import { WorkbenchContainer } from './WorkbenchContainer'

interface StreamEventLog {
  id: string
  timestamp: string
  type: string
  data: any
  diff?: {
    token: string
    before: string
    after: string
  }
}

// Global event listener for debug
const listeners: ((event: any) => void)[] = []

export const logStreamEvent = (event: any) => {
  listeners.forEach(l => l(event))
}

/**
 * Optimized Log Item Component
 * Uses memo to prevent re-rendering of old logs when new ones arrive.
 * Delays JSON stringification until expansion.
 */
const LogItem = memo(({ log }: { log: StreamEventLog }) => {
  const [isExpanded, setIsExpanded] = useState(false)

  // Lazy calculate JSON only when needed
  const jsonContent = useMemo(() => {
    if (!isExpanded) return ''
    try {
      return JSON.stringify(log.data, null, 2)
    } catch {
      return '[Circular or Invalid JSON]'
    }
  }, [isExpanded, log.data])

  return (
    <div className="border-b border-white/5 pb-1 mb-1 last:border-0 group">
      <div className="flex items-center gap-2 mb-1">
        <span className="text-gray-500 text-[10px]">[{log.timestamp}]</span>
        <span className={`font-bold text-[11px] ${getEventTypeColor(log.type)}`}>{log.type}</span>
      </div>
      
      {/* Token Merge Analysis */}
      {log.diff && (
        <div className="bg-white/5 p-1 rounded mb-1 border border-white/5">
          <div className="flex gap-2 font-mono text-[11px]">
            <span className="text-green-400">Token: "{log.diff.token.replace(/\n/g, '⏎')}"</span>
          </div>
          <div className="grid grid-cols-2 gap-2 mt-1 text-[10px]">
            <div className="text-gray-400 truncate">Before: ...{log.diff.before.replace(/\n/g, '⏎')}</div>
            <div className="text-yellow-400 truncate">After: ...{log.diff.after.replace(/\n/g, '⏎')}</div>
          </div>
        </div>
      )}

      {/* Raw Data (Click to expand) - Lazy Rendered */}
      <div>
        <button 
          onClick={() => setIsExpanded(!isExpanded)}
          className="flex items-center gap-1 text-[10px] text-gray-500 hover:text-gray-300 cursor-pointer select-none"
        >
          {isExpanded ? <ChevronDown size={10} /> : <ChevronRight size={10} />}
          Raw Data
        </button>
        
        {isExpanded && (
          <pre className="whitespace-pre-wrap mt-1 text-[10px] text-gray-400 bg-black/30 p-2 rounded overflow-x-auto animate-in fade-in slide-in-from-top-1 duration-200">
            {jsonContent}
          </pre>
        )}
      </div>
    </div>
  )
})

LogItem.displayName = 'LogItem'

interface StreamWorkbenchProps {
  debugMode: boolean
  isOpen: boolean
  onClose: () => void
}

const MAX_LOGS = 100

interface UseStreamLogsArgs {
  isPaused: boolean
  isMinimized: boolean
}

interface UseStreamLogsResult {
  logs: StreamEventLog[]
  scrollRef: React.RefObject<HTMLDivElement | null>
  clearLogs: () => void
}

function useStreamLogs({ isPaused, isMinimized }: UseStreamLogsArgs): UseStreamLogsResult {
  const [logs, setLogs] = useState<StreamEventLog[]>([])
  const scrollRef = useRef<HTMLDivElement>(null)
  const accumulatedRef = useRef('')
  const bufferRef = useRef<StreamEventLog[]>([])

  useEffect(() => {
    if (!isMinimized && bufferRef.current.length > 0) {
      setLogs((prev) => {
        const merged = [...prev, ...bufferRef.current]
        bufferRef.current = []
        return merged.slice(-MAX_LOGS)
      })
    }
  }, [isMinimized])

  useEffect(() => {
    const handler = (event: any) => {
      if (isPaused) return

      const log = createLog(event, accumulatedRef)

      if (isMinimized) {
        bufferRef.current.push(log)
        if (bufferRef.current.length > MAX_LOGS) {
          bufferRef.current = bufferRef.current.slice(-MAX_LOGS)
        }
      } else {
        setLogs((prev) => {
          const newLogs = [...prev, log]
          if (newLogs.length > MAX_LOGS) return newLogs.slice(-MAX_LOGS)
          return newLogs
        })
      }
    }

    listeners.push(handler)
    return () => {
      const idx = listeners.indexOf(handler)
      if (idx >= 0) listeners.splice(idx, 1)
    }
  }, [isPaused, isMinimized])

  useEffect(() => {
    if (scrollRef.current && !isPaused && !isMinimized) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }, [logs, isPaused, isMinimized])

  const clearLogs = useCallback(() => {
    setLogs([])
    accumulatedRef.current = ''
    bufferRef.current = []
  }, [])

  return { logs, scrollRef, clearLogs }
}

function createLog(
  event: any,
  accumulatedRef: React.MutableRefObject<string>
): StreamEventLog {
  const eventType = event.event || event.type
  const data = event.data
  let diff: StreamEventLog['diff']

  if (eventType === 'llm_token' || eventType === 'content_chunk') {
    const token = data?.content || data?.delta?.text || data?.token || ''
    if (token) {
      const before = accumulatedRef.current
      const after = mergeStreamingText(before, token)
      accumulatedRef.current = after
      diff = {
        token,
        before: before.slice(-20),
        after: after.slice(-20),
      }
    }
  } else if (eventType === 'pipeline_start' || eventType === 'session_initialized') {
    accumulatedRef.current = ''
  }

  return {
    id: Math.random().toString(36).slice(2),
    timestamp: new Date().toLocaleTimeString(),
    type: eventType,
    data,
    diff,
  }
}

interface StreamWorkbenchToolbarProps {
  isPaused: boolean
  logCount: number
  onTogglePause: () => void
  onClear: () => void
}

function StreamWorkbenchToolbar({
  isPaused,
  logCount,
  onTogglePause,
  onClear,
}: StreamWorkbenchToolbarProps) {
  return (
    <div className="flex items-center gap-1 p-2 border-b border-ide-border bg-ide-bg shrink-0">
      <IconButton
        onClick={onTogglePause}
        icon={isPaused ? <Play size={12} /> : <Pause size={12} />}
        size="xs"
        title={isPaused ? 'Resume' : 'Pause'}
        className={isPaused ? 'text-yellow-400' : 'text-green-400'}
      />
      <IconButton
        onClick={onClear}
        icon={<Trash2 size={12} />}
        size="xs"
        title="Clear"
      />
      <div className="flex-1" />
      <span className="text-[10px] text-ide-muted">{logCount} events</span>
    </div>
  )
}

function StreamWorkbenchLogList({
  logs,
  scrollRef,
}: {
  logs: StreamEventLog[]
  scrollRef: React.RefObject<HTMLDivElement | null>
}) {
  return (
    <div ref={scrollRef} className="flex-1 overflow-auto p-2 space-y-1 bg-[#1e1e1e] min-h-0">
      {logs.length === 0 && (
        <div className="text-ide-muted text-center mt-10">Waiting for SSE events...</div>
      )}
      {logs.map((log) => (
        <LogItem key={log.id} log={log} />
      ))}
    </div>
  )
}

export function StreamWorkbench({ debugMode, isOpen, onClose }: StreamWorkbenchProps) {
  if (!debugMode || !isOpen) return null
  return <ActiveStreamWorkbench onClose={onClose} />
}

function ActiveStreamWorkbench({ onClose }: { onClose: () => void }) {
  const [isPaused, setIsPaused] = useState(false)
  const [isMinimized, setIsMinimized] = useState(true)
  const { logs, scrollRef, clearLogs } = useStreamLogs({ isPaused, isMinimized })

  return (
    <WorkbenchContainer
      title="Stream Workbench"
      isOpen
      onClose={onClose}
      isMinimized={isMinimized}
      onToggleMinimize={() => setIsMinimized(!isMinimized)}
      initialPosition={{ x: window.innerWidth - 300, y: window.innerHeight - 100 }}
    >
      <StreamWorkbenchToolbar
        isPaused={isPaused}
        logCount={logs.length}
        onTogglePause={() => setIsPaused(!isPaused)}
        onClear={clearLogs}
      />
      <StreamWorkbenchLogList logs={logs} scrollRef={scrollRef} />
    </WorkbenchContainer>
  )
}

function getEventTypeColor(type: string): string {
  if (type.includes('error')) return 'text-red-400'
  if (type.includes('token') || type.includes('chunk')) return 'text-green-400'
  if (type.includes('tool')) return 'text-amber-400'
  if (type.includes('start')) return 'text-blue-400'
  if (type.includes('end') || type.includes('complete')) return 'text-purple-400'
  return 'text-gray-400'
}
