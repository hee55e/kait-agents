/**
 * nodeValidation.ts - 노드별 필수 필드 검증 유틸리티
 *
 * 각 노드 타입별로 필수 Settings이 비어있는지 검사하여
 * 경고 아이콘 표시 여부를 결정합니다.
 *
 * 네이밍 규칙:
 * - API 데이터 필드: snake_case (llm_config, tool_name, tool_config)
 * - Store 내부 필드: 일부 camelCase (processorId)
 */

/**
 * Node types supported by KAIT graph
 */
export type NodeType =
  | 'llm_node'
  | 'tool_node'
  | 'api_node'
  | 'script_node'
  | 'subgraph_node'
  | 'hitl_node'
  | 'merge_node'
  | 'input_node'
  | 'output_node'
  | 'processor_node'
  | 'processor'
  | string; // Allow unknown types

/**
 * LLM configuration (snake_case - Backend is Law)
 */
export interface LLMConfig {
  provider?: string;
  model?: string;
  temperature?: number;
  max_tokens?: number;
  api_key?: string;
  api_key_env?: string;
  base_url?: string;
  [key: string]: unknown;
}

/**
 * API node configuration (snake_case - Backend is Law)
 */
export interface APINodeConfig {
  url?: string;
  method?: string;
  headers?: Record<string, string>;
  body?: unknown;
  [key: string]: unknown;
}

/**
 * Subgraph node configuration (snake_case - Backend is Law)
 */
export interface SubgraphNodeConfig {
  ai_instance_id?: string;
  target_pipeline_id?: string;
  [key: string]: unknown;
}

/**
 * Node data structure
 * Mixed naming convention:
 * - API fields: snake_case (llm_config, tool_name)
 * - Store internal fields: camelCase (processorId)
 */
export interface NodeData {
  // LLM node fields (snake_case from API)
  llm_config?: LLMConfig;

  // Tool node fields (snake_case from API)
  tool_name?: string;
  tool_config?: Record<string, unknown>;

  // API node fields
  config?: APINodeConfig | SubgraphNodeConfig | Record<string, unknown>;

  // Processor node fields (camelCase - graphStore internal)
  processorId?: string;

  // Generic fields
  label?: string;
  [key: string]: unknown;
}

/**
 * Validation result structure
 */
export interface ValidationResult {
  isValid: boolean;
  missingFields: string[];
}

/**
 * 노드 타입별 필수 Settings 검증
 * @param nodeType - 노드 타입
 * @param data - 노드 데이터
 * @returns 검증 결과 (isValid, missingFields)
 */
export function validateNodeConfig(
  nodeType: NodeType,
  data: NodeData | null | undefined
): ValidationResult {
  const missingFields: string[] = [];

  if (!data) {
    return { isValid: false, missingFields: ['data'] };
  }

  switch (nodeType) {
    case 'llm_node': {
      const config = data.llm_config || {};
      if (!config.provider) missingFields.push('provider');
      if (!config.model) missingFields.push('model');
      break;
    }

    case 'tool_node': {
      if (!data.tool_name) {
        missingFields.push('tool_name');
      }
      break;
    }

    case 'api_node': {
      const config = (data.config as APINodeConfig) || {};
      if (!config.url) missingFields.push('url');
      break;
    }

    case 'script_node': {
      // script_node는 기본 템플릿이 있으므로 필수 없음
      // 실행 시 코드가 없으면 기본 pass-through 동작
      break;
    }

    case 'subgraph_node': {
      const config = (data.config as SubgraphNodeConfig) || {};
      if (!config.ai_instance_id && !config.target_pipeline_id) {
        missingFields.push('ai_instance_id');
      }
      break;
    }

    case 'hitl_node': {
      // HITL 노드는 기본 prompt가 있으므로 필수 없음
      break;
    }

    case 'merge_node': {
      // merge_node는 기본 전략이 있으므로 필수 없음
      break;
    }

    case 'input_node': {
      // input_node: required=true일 때만 검증
      // default_value 또는 prompt_at_runtime 중 하나 필요
      const config = (data.config as Record<string, unknown>) || {};
      const isRequired = config.required === true;
      const hasDefault = config.default_value !== undefined && config.default_value !== '';
      const hasPrompt = config.prompt_at_runtime === true;
      if (isRequired && !hasDefault && !hasPrompt) {
        missingFields.push('default_value or prompt_at_runtime');
      }
      break;
    }

    case 'processor_node':
    case 'processor': {
      // processorId는 graphStore에서 camelCase로 변환되어 Save됨
      if (!data.processorId) {
        missingFields.push('processor_id');
      }
      break;
    }

    default:
      break;
  }

  return {
    isValid: missingFields.length === 0,
    missingFields,
  };
}

/**
 * 검증 결과를 기반으로 경고 메시지 Create
 * @param missingFields - 누락된 필드 목록
 * @returns 경고 메시지 또는 null
 */
export function getValidationMessage(missingFields: string[]): string | null {
  if (missingFields.length === 0) return null;
  return `pilsu Settings nurak:${missingFields.join(', ')}`;
}
