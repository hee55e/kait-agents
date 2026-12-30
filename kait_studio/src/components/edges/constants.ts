import { ArrowRight, Clock, GitBranch, GitMerge, RotateCw, Shuffle, type LucideIcon } from 'lucide-react'

/** Edge type key */
export type EdgeTypeKey = 'linear' | 'conditional' | 'parallel' | 'selective' | 'cyclic' | 'await'

/** Edge type info */
export interface EdgeTypeInfo {
  label: string
  description: string
  icon: LucideIcon
  color: string
  bgColor: string
  borderColor: string
}

/**
 * 엣지 타입 Info
 * CSS 변수 기반 테마 시스템 사용 (components.css의 edge 클래스 참조)
 */
export const EDGE_TYPES: Record<EdgeTypeKey, EdgeTypeInfo> = {
  linear: {
    label: 'Linear',
    description: 'Sequential execution (A → B)',
    icon: ArrowRight,
    color: 'text-edge-linear',
    bgColor: 'bg-edge-linear-icon',
    borderColor: 'accent-border-blue',
  },
  conditional: {
    label: 'Conditional',
    description: 'Conditional branch (if/else)',
    icon: GitBranch,
    color: 'text-edge-conditional',
    bgColor: 'bg-edge-conditional-icon',
    borderColor: 'accent-border-yellow',
  },
  parallel: {
    label: 'Parallel',
    description: 'Parallel execution (concurrent processing)',
    icon: GitMerge,
    color: 'text-edge-parallel',
    bgColor: 'bg-edge-parallel-icon',
    borderColor: 'accent-border-green',
  },
  selective: {
    label: 'Selective',
    description: 'AI selection (routing)',
    icon: Shuffle,
    color: 'text-edge-selective',
    bgColor: 'bg-edge-selective-icon',
    borderColor: 'accent-border-purple',
  },
  cyclic: {
    label: 'Cyclic',
    description: 'Loop execution (repetition)',
    icon: RotateCw,
    color: 'text-edge-cyclic',
    bgColor: 'bg-edge-cyclic-icon',
    borderColor: 'accent-border-orange',
  },
  await: {
    label: 'Await',
    description: 'Wait for multiple input dependencies',
    icon: Clock,
    color: 'text-edge-await',
    bgColor: 'bg-edge-await-icon',
    borderColor: 'accent-border-teal',
  },
}
