/**
 * Graph Visualization Abstraction Layer
 * 
 * 이 모듈은 다양한 그래프 시각화 모드를 위한 공통 인터페이스와 유틸리티를 제공합니다.
 * 새로운 시각화를 만들 때 이 패턴을 따르면 됩니다.
 * 
 * ## 핵심 원칙
 * 
 * 1. **데이터 소스는 백엔드 Manifest가 진실의 원천**
 *    - 노드 타입, 엣지 타입은 useEdgeTypes, useNodeTypes 훅에서 가져옴
 *    - 프론트엔드 하드Coding은 fallback/확장 스타일만
 * 
 * 2. **시각화는 렌더링만 담당**
 *    - 데이터 조작은 graphStore에서
 *    - 시각화는 "어떻게 보여줄지"만 결정
 * 
 * 3. **확장 스타일은 오버레이 패턴**
 *    - 기본 스타일: manifest ui_config
 *    - 확장 스타일: 시각화별 theme overlay
 * 
 * ## 디렉토리 구조
 * 
 * ```
 * visualizations/
 * ├── index.ts                    # 시각화 레지스트리
 * ├── types.ts                    # 공통 타입 정의
 * ├── hooks/
 * │   ├── useVisualizationData.ts # 데이터 변환 훅 (공통)
 * │   └── useNodeTypeStyles.ts    # 노드 스타일 훅 (manifest 기반)
 * ├── utils/
 * │   └── styleResolver.ts        # 스타일 해석 유틸리티
 * └── [visualization-name]/       # 개별 시각화 모듈
 *     ├── index.ts
 *     ├── Canvas.tsx
 *     ├── nodes/
 *     ├── edges/
 *     └── theme.ts                # 시각화별 확장 스타일
 * ```
 */

import type { Node, Edge, NodeProps, EdgeProps } from '@xyflow/react'
import type { ComponentType } from 'react'

// =============================================================================
// Core Types
// =============================================================================

/**
 * 시각화 모드 식별자
 */
export type VisualizationMode = 'workflow' | 'signalflow' | 'mindmap' | 'timeline' | 'circuit' | 'cascade'

/**
 * 시각화 모듈 메타데이터
 */
export interface VisualizationMeta {
    /** 고유 식별자 */
    id: VisualizationMode
    /** 표시 이름 */
    displayName: string
    /** 설명 */
    description: string
    /** 아이콘 (Lucide 아이콘 이름) */
    icon: string
    /** Edit 가능 여부 */
    supportsEditing: boolean
    /** 최소 노드 수 요구사항 (0이면 제한 없음) */
    minNodes: number
    /** 지원하는 노드 타입 (빈 배열이면 모든 타입) */
    supportedNodeTypes: string[]
    /** 지원하는 엣지 타입 (빈 배열이면 모든 타입) */
    supportedEdgeTypes: string[]
}

/**
 * 시각화 모듈 인터페이스
 */
export interface VisualizationModule {
    /** 메타데이터 */
    meta: VisualizationMeta
    /** 캔버스 컴포넌트 */
    Canvas: ComponentType<VisualizationCanvasProps>
    /** 노드 타입 맵 (React Flow용) */
    nodeTypes: Record<string, ComponentType<NodeProps<any>>>
    /** 엣지 타입 맵 (React Flow용) */
    edgeTypes: Record<string, ComponentType<EdgeProps<any>>>
    /** 노드 데이터 변환 함수 */
    transformNode: NodeTransformer
    /** 엣지 데이터 변환 함수 */
    transformEdge: EdgeTransformer
    /** 시각화별 확장 스타일 */
    themeOverrides?: ThemeOverrides
}

/**
 * 시각화 캔버스 공통 Props
 */
export interface VisualizationCanvasProps {
    /** Add CSS 클래스 */
    className?: string
    /** Edit 모드 여부 */
    editable?: boolean
    /** 노드 클릭 콜백 */
    onNodeClick?: (nodeId: string) => void
    /** 엣지 클릭 콜백 */
    onEdgeClick?: (edgeId: string) => void
    /** Enable 상태 (포커스/표시 여부) */
    isActive?: boolean

    /** Explicit AI identity captured by the owning graph surface. */
    aiInstanceId?: string
}

/**
 * 노드 변환 함수 타입
 */
export type NodeTransformer = (
    node: Node,
    nodeTypeMeta: NodeTypeMeta | undefined
) => Node

/**
 * 엣지 변환 함수 타입
 */
export type EdgeTransformer = (
    edge: Edge,
    edgeTypeMeta: EdgeTypeMeta | undefined
) => Edge

// =============================================================================
// Metadata Types (백엔드 Manifest 기반)
// =============================================================================

/**
 * 노드 타입 메타데이터 (백엔드 manifest에서 로드)
 */
export interface NodeTypeMeta {
    type_name: string
    display_name: string
    description: string
    icon: string
    color: string
    category: string
}

/**
 * 엣지 타입 메타데이터 (백엔드 manifest에서 로드)
 * useEdgeTypes()에서 반환하는 EdgeTypeInfo와 동일
 */
export interface EdgeTypeMeta {
    type_name: string
    display_name: string
    description: string
    icon: string
    color: string
    category: string
    target_mode: 'single' | 'multiple' | 'conditional' | 'multiple_inbound'
    direction?: 'outbound' | 'inbound'
}

// =============================================================================
// Theme & Style Types
// =============================================================================

/**
 * 시각화별 테마 오버라이드
 */
export interface ThemeOverrides {
    /** 배경 스타일 */
    background?: {
        variant: 'dots' | 'lines' | 'cross' | 'none'
        color?: string
        gap?: number
    }
    /** 노드 스타일 오버라이드 */
    nodeStyle?: {
        borderRadius?: number
        borderWidth?: number
        shadow?: string
    }
    /** 엣지 스타일 오버라이드 */
    edgeStyle?: {
        strokeWidth?: number
        animated?: boolean
        markerEnd?: string
    }
    /** 확장 스타일 매핑 (노드 타입 -> Add 스타일) */
    nodeExtensions?: Record<string, NodeStyleExtension>
    /** 확장 스타일 매핑 (엣지 타입 -> Add 스타일) */
    edgeExtensions?: Record<string, EdgeStyleExtension>
}

/**
 * 노드 확장 스타일 (시각화별)
 */
export interface NodeStyleExtension {
    /** 대체 아이콘 */
    icon?: string
    /** 대체 라벨 (간단한 표시용) */
    shortLabel?: string
    /** Add CSS 클래스 */
    className?: string
    /** 카테고리 (스타일링 그룹핑용) */
    styleCategory?: string
}

/**
 * 엣지 확장 스타일 (시각화별)
 */
export interface EdgeStyleExtension {
    /** 선 패턴 */
    strokePattern?: 'solid' | 'dashed' | 'dotted'
    /** 대체 색상 (CSS 변수 이름) */
    colorVar?: string
    /** 애니메이션 여부 */
    animated?: boolean
}

// =============================================================================
// Utility Functions
// =============================================================================

/**
 * 노드 타입 정규화
 * 다양한 형식의 노드 타입 문자열을 표준 형식으로 변환
 */
export function normalizeNodeType(rawType: string | undefined): string {
    if (!rawType) return 'processor'

    // snake_case, camelCase, PascalCase 모두 처리
    const normalized = rawType
        .replace(/([A-Z])/g, '_$1')
        .toLowerCase()
        .replace(/^_/, '')
        .replace(/_node$/, '')

    return normalized
}

/**
 * 엣지 타입 정규화
 */
export function normalizeEdgeType(rawType: string | undefined): string {
    if (!rawType) return 'linear'

    // React Flow 기본 타입들은 linear로 매핑
    if (['bezier', 'smoothstep', 'step', 'straight', 'default'].includes(rawType)) {
        return 'linear'
    }

    return rawType
}

