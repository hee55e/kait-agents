/**
 * 노드의 표시 이름을 가져오는 유틸리티
 *
 * - Processor 참조 노드: processors store에서 실시간으로 name 가져오기
 * - 인라인 노드 (llm_node, tool_node): label 사용
 */

/**
 * Backend API ProcessorUnit (snake_case as per Backend is Law)
 */
export interface ProcessorUnit {
  processor_id: string;
  name: string;
  processor_type: string;
  config: Record<string, unknown>;
  perception_pipeline?: string[];
  allowed_tools?: string[];
}

/**
 * React Flow node data structure (camelCase for internal use)
 */
export interface NodeData {
  label?: string;
  processorId?: string;
  [key: string]: unknown;
}

/**
 * React Flow Node structure
 */
export interface FlowNode {
  id: string;
  type?: string;
  data?: NodeData;
  position?: { x: number; y: number };
  [key: string]: unknown;
}

/**
 * 노드의 현재 표시 이름을 가져옵니다
 * @param node - React Flow 노드
 * @param processors - processors store 배열
 * @returns 노드의 표시 이름
 */
export function getNodeDisplayName(
  node: FlowNode | null | undefined,
  processors?: ProcessorUnit[] | null
): string {
  if (!node) return 'Unknown Node';

  // Processor 참조 노드: processorId로 실시간 조회
  if (node.data?.processorId && processors) {
    const processor = processors.find(
      (p) => p.processor_id === node.data?.processorId
    );
    if (processor) {
      return processor.name;
    }
  }

  // 인라인 노드 또는 프로세서를 못 찾은 경우: label 사용
  return node.data?.label || node.id;
}
