/**
 * Node Components Export
 *
 * 구조:
 * - BaseNode: 공통 레이아웃/스타일
 * - DynamicHandle: 연결 수 표시가 가능한 핸들 (2개+ 연결 시 배지 표시)
 * - LLMNode: 인라인 LLM 노드
 * - ToolNode: 인라인 Tool 노드
 * - ProcessorNode: 프로세서 참조 노드 (타입별 분기)
 *   - ProcessorNode/LLMProcessor: LLM Unit
 *   - ProcessorNode/ToolProcessor: Tool Unit
 *   - ProcessorNode/APIProcessor: API Unit
 *
 * 새로운 노드 타입 Add 방법:
 * 1. 새 파일 Create (예: ChainNode.jsx)
 * 2. BaseNode 컴포넌트 활용 (또는 DynamicHandle 직접 사용)
 * 3. 여기서 export
 * 4. GraphCanvas nodeTypes에 등록
 * 5. graphStore에서 타입 분기 Add
 */

// 공통 컴포넌트
export * from './BaseNode'
export { default as BaseNode } from './BaseNode'
export { default as DynamicHandle } from './DynamicHandle'

// 인라인 노드
export { default as LLMNode } from './LLMNode'
export { default as ToolNode } from './ToolNode'
export { default as NoteNode } from './NoteNode'

// 프로세서 참조 노드
export { default as ProcessorNode } from './ProcessorNode'
