/**
 * ChipNode - IC 형태의 노드 컴포넌트
 * 
 * 전자 회로의 집적 회로(IC) 칩 형태로 노드를 렌더링합니다.
 * 각 노드 타입에 따라 다른 심볼과 스타일을 Apply합니다.
 */

import { memo, useMemo } from 'react'
import { Handle, Position, type NodeProps, type Node } from '@xyflow/react'
import { shallow } from 'zustand/shallow'
import useGraphStoreContext from '@/components/graph/state/useGraphStoreContext'
import clsx from 'clsx'
import {
    Cpu, Plug, Radio, Binary, Hand, GitMerge,
    LogIn, LogOut, Shield, Layers, Settings2, StickyNote
} from 'lucide-react'
import { NodeEntryMark, NodeOutputModeBadge } from '../../../../nodes/common/NodeMetaMarks'

import type { ChipNodeData } from '../types'
import { SCHEMATIC_SYMBOLS } from '../types'

// Icon mapping
const ICON_MAP = {
    cpu: Cpu,
    plug: Plug,
    radio: Radio,
    binary: Binary,
    hand: Hand,
    'git-merge': GitMerge,
    'log-in': LogIn,
    'log-out': LogOut,
    shield: Shield,
    layers: Layers,
    'settings-2': Settings2,
    'sticky-note': StickyNote,
}

// Define the node type
type ChipNodeType = Node<ChipNodeData, 'chip'>

// Default symbol for unknown node types
const DEFAULT_SYMBOL = {
    icon: 'settings-2',
    label: '?',
    description: 'Unknown Node Type',
    category: 'processor' as const
}

function ChipNode({ id, data, selected }: NodeProps<ChipNodeType>) {
    // Fallback for unknown node types
    const symbol = SCHEMATIC_SYMBOLS[data.nodeType] || DEFAULT_SYMBOL
    const IconComponent = ICON_MAP[symbol.icon as keyof typeof ICON_MAP] || Cpu

    // Subscribe to store for real-time status updates without parent re-renders
    const storeStatus = useGraphStoreContext((state) => state.nodeStatuses[id], shallow)

    // Determine effective status (prefer store status over data.status if available)
    // Note: SignalFlowCanvas will stop passing valid status in data.status to prevent re-renders
    const rawStatus = storeStatus || data.status || 'idle'

    // Map raw status to visual status
    const status = useMemo(() => {
        const map: Record<string, ChipNodeData['status']> = {
            'running': 'active',
            'completed': 'complete',
            'failed': 'error',
            'queued': 'waiting',
            'idle': 'idle',
        }
        return map[rawStatus] || (rawStatus as ChipNodeData['status']) || 'idle'
    }, [rawStatus])

    // 상태에 따른 스타일
    const statusStyles = useMemo(() => {
        switch (status) {
            case 'active':
                return 'chip-active'
            case 'complete':
                return 'chip-complete'
            case 'error':
                return 'chip-error'
            case 'waiting':
                return 'chip-waiting'
            default:
                return 'chip-idle'
        }
    }, [status])

    // Input 핀 렌더링
    const inputHandles = useMemo(() => {
        const pins = []
        const pinCount = data.inputPins || 1
        for (let i = 0; i < pinCount; i++) {
            const offset = ((i + 1) / (pinCount + 1)) * 100
            pins.push(
                <Handle
                    key={`in-${i}`}
                    type="target"
                    position={Position.Left}
                    id={`in-${i}`}
                    className="chip-pin chip-pin-input"
                    style={{ top: `${offset}%` }}
                />
            )
        }
        return pins
    }, [data.inputPins])

    // 출력 핀 렌더링
    const outputHandles = useMemo(() => {
        const pins = []
        const pinCount = data.outputPins || 1
        for (let i = 0; i < pinCount; i++) {
            const offset = ((i + 1) / (pinCount + 1)) * 100
            pins.push(
                <Handle
                    key={`out-${i}`}
                    type="source"
                    position={Position.Right}
                    id={`out-${i}`}
                    className="chip-pin chip-pin-output"
                    style={{ top: `${offset}%` }}
                />
            )
        }
        return pins
    }, [data.outputPins])

    return (
        <div
            className={clsx(
                'chip-node',
                `chip-${symbol.category}`,
                statusStyles,
                selected && 'chip-selected'
            )}
        >
            {/* Input 핀들 */}
            {inputHandles}
            <NodeEntryMark
                isEntry={data.isEntry as boolean | undefined}
                size="compact"
                className="!border !border-amber-400/70"
            />

            {/* 칩 본체 */}
            <div className="chip-body">
                {/* 상단: 타입 라벨 */}
                <div className="chip-header">
                    <span className="chip-type-label">{symbol.label}</span>
                </div>

                {/* 중앙: 아이콘 */}
                <div className="chip-icon">
                    <IconComponent size={24} strokeWidth={1.5} />
                </div>

                {/* 하단: 노드 이름 */}
                <div className="chip-label">
                    {data.label}
                </div>

                {/* 상태 표시등 */}
                <div className={clsx('chip-status-led', `led-${status}`)} />
            </div>

            {/* 출력 핀들 */}
            {outputHandles}
            <NodeOutputModeBadge
                isTerminal={data.isTerminal as boolean | undefined}
                showLabel={false}
                placement="corner-bottom-right"
                size="compact"
                className="!border"
            />

            {/* Select 시 노치 표시 (IC 방향 표시) */}
            {selected && <div className="chip-notch" />}
        </div>
    )
}

export default memo(ChipNode)
