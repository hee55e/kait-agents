import { memo } from 'react'
import { Handle, Position, type Node, type NodeProps } from '@xyflow/react'
import {
    Brain,
    Wrench,
    Globe,
    Code,
    User,
    Layers,
    Cpu,
    FileText,
    Play,
    CheckCircle2,
    AlertCircle,
    Clock,
    Pause
} from 'lucide-react'
import clsx from 'clsx'
import { NodeEntryMark, NodeOutputModeBadge } from '../../../../nodes/common/NodeMetaMarks'

import { normalizeNodeType } from '../../types'

export interface TimeBarNodeData extends Record<string, unknown> {
    label: string
    status: 'idle' | 'running' | 'complete' | 'error' | 'paused'
    duration?: string
    startTime?: string
    typeLabel?: string
    nodeType?: string
    isEntry?: boolean
    isTerminal?: boolean
}

const getIconForType = (type: string) => {
    // Already normalized by caller
    switch (type) {
        case 'llm': return Brain
        case 'tool': return Wrench
        case 'api': return Globe
        case 'script': return Code
        case 'hitl': return User
        case 'subgraph': return Layers
        case 'note': return FileText
        default: return Cpu
    }
}

const getStatusIcon = (status: string) => {
    switch (status) {
        case 'running': return Play
        case 'complete': return CheckCircle2
        case 'error': return AlertCircle
        case 'paused': return Pause
        default: return null
    }
}

function TimeBarNode({ data, selected }: NodeProps<Node<TimeBarNodeData>>) {
    const normalizedType = normalizeNodeType(data.nodeType)
    const typeClass = `type-${normalizedType}`
    const statusClass = `status-${data.status}`

    const TypeIcon = getIconForType(normalizedType)
    const StatusOverlayIcon = getStatusIcon(data.status)
    const typeLabel = (data.typeLabel || normalizedType || 'Node').toUpperCase()

    // Status Ring Color Logic
    const isRunning = data.status === 'running'
    const isError = data.status === 'error'

    return (
        <div className={clsx('time-bar-node', typeClass, statusClass, selected && 'selected')}>
            {/* Connection Handles (Hidden) */}
            <Handle type="target" position={Position.Left} className="opacity-0" />
            <Handle type="source" position={Position.Right} className="opacity-0" />
            <NodeEntryMark
                isEntry={data.isEntry}
                size="compact"
                className="!border !border-amber-300/80 !bg-white/90 !text-amber-600"
            />
            <NodeOutputModeBadge
                isTerminal={data.isTerminal}
                showLabel={false}
                placement="inset-top-right"
                size="compact"
                className="!bg-white/90 !border-white/70"
            />

            {/* Inner Content Layout: [IconBox] [Label] */}
            <div className="flex items-center h-full w-full px-2 gap-2">

                {/* 1. Icon Avatar */}
                <div className="time-bar-icon-box shrink-0">
                    <TypeIcon size={14} className="time-bar-icon" />
                    {StatusOverlayIcon && (
                        <div className={clsx("status-overlay-badge", data.status)}>
                            <StatusOverlayIcon size={7} strokeWidth={4} />
                        </div>
                    )}
                </div>

                {/* 2. Text Content */}
                <div className="flex flex-col justify-center min-w-0 flex-1">
                    <span className="time-bar-label drop-shadow-sm">
                        {data.label}
                    </span>
                    {/* Optional: Subtext for duration/type if enough height */}
                    <div className="time-bar-subtext">
                        <span className="time-bar-meta tracking-wider leading-none">
                            {typeLabel}
                        </span>
                        {data.duration && (
                            <span className="time-bar-meta font-mono leading-none">
                                • {data.duration}
                            </span>
                        )}
                    </div>
                </div>
            </div>

            {/* Running Animation Overlay */}
            {isRunning && <div className="running-scanline" />}
        </div>
    )
}

export default memo(TimeBarNode)
