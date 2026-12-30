/**
 * Signal Flow Visualization - Theme Extensions
 * 
 * 전자 회로 스타일을 위한 확장 스타일 정의
 * 기본 스타일은 백엔드 manifest에서 가져오고, 여기서는 "전자 회로 느낌" 오버레이만 정의
 */

import type { ThemeOverrides, NodeStyleExtension, EdgeStyleExtension } from '../types'

// =============================================================================
// Node Style Extensions (회로 심볼 매핑)
// =============================================================================

/**
 * 노드 타입별 전자 회로 심볼
 * manifest의 기본 스타일을 오버라이드하지 않고, 확장 스타일만 Add
 */
export const NODE_CIRCUIT_SYMBOLS: Record<string, NodeStyleExtension> = {
    llm: {
        icon: 'cpu',
        shortLabel: 'μP',
        styleCategory: 'processor',
    },
    tool: {
        icon: 'plug',
        shortLabel: 'I/O',
        styleCategory: 'io',
    },
    api: {
        icon: 'radio',
        shortLabel: 'TX/RX',
        styleCategory: 'io',
    },
    script: {
        icon: 'binary',
        shortLabel: 'FPGA',
        styleCategory: 'logic',
    },
    hitl: {
        icon: 'hand',
        shortLabel: 'SW',
        styleCategory: 'control',
    },
    merge: {
        icon: 'git-merge',
        shortLabel: 'Σ',
        styleCategory: 'logic',
    },
    input: {
        icon: 'log-in',
        shortLabel: 'IN',
        styleCategory: 'io',
    },
    output: {
        icon: 'log-out',
        shortLabel: 'OUT',
        styleCategory: 'io',
    },
    sandbox: {
        icon: 'shield',
        shortLabel: 'ISO',
        styleCategory: 'processor',
    },
    subgraph: {
        icon: 'layers',
        shortLabel: 'IC',
        styleCategory: 'processor',
    },
    processor: {
        icon: 'settings-2',
        shortLabel: 'DSP',
        styleCategory: 'processor',
    },
    note: {
        icon: 'sticky-note',
        shortLabel: '—',
        styleCategory: 'annotation',
    },
}

// =============================================================================
// Edge Style Extensions (와이어 스타일)
// =============================================================================

/**
 * 엣지 타입별 와이어 스타일
 */
export const EDGE_WIRE_STYLES: Record<string, EdgeStyleExtension> = {
    linear: {
        strokePattern: 'solid',
        colorVar: '--edge-linear',
    },
    conditional: {
        strokePattern: 'dashed',
        colorVar: '--edge-conditional',
    },
    selective: {
        strokePattern: 'solid',
        colorVar: '--edge-selective',
    },
    parallel: {
        strokePattern: 'solid',
        colorVar: '--edge-parallel',
    },
    cyclic: {
        strokePattern: 'solid',
        colorVar: '--edge-cyclic',
    },
    await: {
        strokePattern: 'dotted',
        colorVar: '--edge-await',
    },
    routing: {
        strokePattern: 'solid',
        colorVar: '--accent-primary',
    },
    error: {
        strokePattern: 'dashed',
        colorVar: '--accent-error',
    },
    interrupt: {
        strokePattern: 'dotted',
        colorVar: '--accent-warning',
    },
}

// =============================================================================
// Theme Overrides
// =============================================================================

export const signalFlowTheme: ThemeOverrides = {
    background: {
        variant: 'lines',
        gap: 20,
    },
    nodeStyle: {
        borderRadius: 2,  // IC chips are very square
        borderWidth: 2,
    },
    edgeStyle: {
        strokeWidth: 2,
    },
    nodeExtensions: NODE_CIRCUIT_SYMBOLS,
    edgeExtensions: EDGE_WIRE_STYLES,
}
