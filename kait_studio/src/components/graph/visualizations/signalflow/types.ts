/**
 * Signal Flow Visualization Types
 */

// =============================================================================
// Node Types
// =============================================================================

/**
 * 칩 노드의 데이터 구조
 * 전자 회로의 IC(Integrated Circuit)를 시각적으로 표현
 */
export interface ChipNodeData {
    /** Index signature for React Flow v12 compatibility */
    [key: string]: unknown

    /** 노드 라벨 (IC 이름) */
    label: string

    /** 노드 타입 (llm, tool, script 등) */
    nodeType: 'llm' | 'tool' | 'api' | 'script' | 'hitl' | 'merge' | 'input' | 'output' | 'sandbox' | 'subgraph' | 'processor' | 'note'

    /** 프로세서 ID (있는 경우) */
    processorId?: string

    /** 현재 실행 상태 */
    status: 'idle' | 'active' | 'complete' | 'error' | 'waiting'

    /** Input 핀 개수 */
    inputPins: number

    /** 출력 핀 개수 */
    outputPins: number

    /** Add Settings */
    config?: Record<string, unknown>

    /** 백엔드 기준 엔트리 포인트 여부 */
    isEntry?: boolean

    /** 백엔드 기준 terminal 모드 여부 (undefined면 미결정) */
    isTerminal?: boolean

    /** Manifest 메타데이터 (백엔드에서 로드) */
    meta?: {
        displayName: string
        icon: string
        color: string
        category: string
        shortLabel?: string
    }
}

// =============================================================================
// Edge Types
// =============================================================================

/**
 * 와이어 엣지의 데이터 구조
 * 전자 회로의 배선/버스를 시각적으로 표현
 */
export interface WireEdgeData {
    /** Index signature for React Flow v12 compatibility */
    [key: string]: unknown

    /** 엣지 타입 (linear, parallel 등) */
    edgeType: 'linear' | 'conditional' | 'selective' | 'parallel' | 'cyclic' | 'await' | 'routing' | 'error' | 'interrupt'

    /** 현재 신호 상태 */
    signalState: 'idle' | 'pulse' | 'high' | 'low' | 'error'

    /** 조건 라벨 (conditional 엣지에서 사용) */
    conditionLabel?: string

    /** 병렬 라인 수 (parallel 엣지에서 사용) */
    busWidth?: number

    /** 애니메이션 Enable 여부 */
    animated?: boolean

    /** Manifest 메타데이터 (백엔드에서 로드) */
    meta?: {
        displayName: string
        color: string
        strokePattern: 'solid' | 'dashed' | 'dotted'
        colorVar?: string
    }
}

// =============================================================================
// Signal Animation
// =============================================================================

export interface SignalPulse {
    /** 펄스 ID */
    id: string

    /** 시작 노드 */
    sourceNodeId: string

    /** 종료 노드 */
    targetNodeId: string

    /** 엣지 ID */
    edgeId: string

    /** 진행률 (0-1) */
    progress: number

    /** 펄스 색상 */
    color: string
}

// =============================================================================
// Schematic Symbols
// =============================================================================

/**
 * 회로도 심볼 매핑
 * 각 노드 타입에 해당하는 전자 회로 심볼 정의
 */
export const SCHEMATIC_SYMBOLS: Record<ChipNodeData['nodeType'], {
    icon: string  // Lucide 아이콘 이름 또는 SVG path
    label: string
    description: string
    category: 'processor' | 'io' | 'logic' | 'memory' | 'control'
}> = {
    llm: {
        icon: 'cpu',
        label: 'μP',
        description: 'Microprocessor - AI inference engine',
        category: 'processor'
    },
    tool: {
        icon: 'plug',
        label: 'I/O',
        description: 'I/O Port - external tool interface',
        category: 'io'
    },
    api: {
        icon: 'radio',
        label: 'TX/RX',
        description: 'Transceiver - API communication module',
        category: 'io'
    },
    script: {
        icon: 'binary',
        label: 'FPGA',
        description: 'FPGA - programmable logic',
        category: 'logic'
    },
    hitl: {
        icon: 'hand',
        label: 'SW',
        description: 'Switch - manual control point',
        category: 'control'
    },
    merge: {
        icon: 'git-merge',
        label: 'Σ',
        description: 'Adder - signal combiner',
        category: 'logic'
    },
    input: {
        icon: 'log-in',
        label: 'IN',
        description: 'Input Port - signal input',
        category: 'io'
    },
    output: {
        icon: 'log-out',
        label: 'OUT',
        description: 'Output Port - signal output',
        category: 'io'
    },
    sandbox: {
        icon: 'shield',
        label: 'ISO',
        description: 'Isolated - sandbox runtime environment',
        category: 'processor'
    },
    subgraph: {
        icon: 'layers',
        label: 'IC',
        description: 'Integrated Circuit - composite circuit',
        category: 'processor'
    },
    processor: {
        icon: 'settings-2',
        label: 'DSP',
        description: 'Digital Signal Processor',
        category: 'processor'
    },
    note: {
        icon: 'sticky-note',
        label: '—',
        description: 'Annotation - juseok',
        category: 'control'
    }
}

// =============================================================================
// Wire Styles
// =============================================================================

/**
 * 엣지 타입별 와이어 스타일 정의
 */
export const WIRE_STYLES: Record<WireEdgeData['edgeType'], {
    strokeWidth: number
    strokePattern: 'solid' | 'dashed' | 'dotted'
    color: string  // CSS 변수 이름
    label: string
}> = {
    linear: {
        strokeWidth: 2,
        strokePattern: 'solid',
        color: '--edge-linear',
        label: 'Signal Wire'
    },
    conditional: {
        strokeWidth: 2,
        strokePattern: 'dashed',
        color: '--edge-conditional',
        label: 'Conditional MUX'
    },
    selective: {
        strokeWidth: 2,
        strokePattern: 'solid',
        color: '--edge-selective',
        label: 'Selective Route'
    },
    parallel: {
        strokeWidth: 2,
        strokePattern: 'solid',
        color: '--edge-parallel',
        label: 'Data Bus'
    },
    cyclic: {
        strokeWidth: 2,
        strokePattern: 'solid',
        color: '--edge-cyclic',
        label: 'Feedback Loop'
    },
    await: {
        strokeWidth: 2,
        strokePattern: 'dotted',
        color: '--edge-await',
        label: 'Sync Latch'
    },
    routing: {
        strokeWidth: 2,
        strokePattern: 'solid',
        color: '--accent-primary',
        label: 'Routing Path'
    },
    error: {
        strokeWidth: 2,
        strokePattern: 'dashed',
        color: '--edge-error',
        label: 'Error Handler'
    },
    interrupt: {
        strokeWidth: 2,
        strokePattern: 'dotted',
        color: '--accent-warning',
        label: 'Interrupt Line'
    }
}
