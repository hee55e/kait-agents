export interface InlineNodeTemplate {
  label: string
  nodeType: string
  llm_config?: Record<string, unknown>
  tool_config?: Record<string, unknown>
  config?: Record<string, unknown>
}

const INLINE_NODE_TEMPLATES: Record<string, InlineNodeTemplate> = {
  llm: { label: 'LLM Node', nodeType: 'llm_node', llm_config: {} },
  tool: { label: 'Tool Node', nodeType: 'tool_node', tool_config: {} },
  note: { label: 'Memo', nodeType: 'note_node', config: {} },
  script: {
    label: 'Script Node',
    nodeType: 'script_node',
    config: {
      code: 'def execute(input_data, ctx, **kwargs):\\n    return input_data',
      timeout_seconds: 5,
      use_isolation: false,
    },
  },
  sandbox: {
    label: 'Sandbox Node',
    nodeType: 'sandbox_node',
    config: {
      implementation: {
        type: 'python',
        code: 'def execute(ctx, input_data, **kwargs):\\n    return input_data',
      },
      timeout_seconds: 5,
      allowed_modules: [],
      max_memory_mb: 128,
    },
  },
  hitl: {
    label: 'HITL Node',
    nodeType: 'hitl_node',
    config: { input_type: 'approval', prompt: 'Do you want to continue?' },
  },
  merge: { label: 'Merge Node', nodeType: 'merge_node', config: { mode: 'strategy', merge_strategy: 'dict' } },
  api: { label: 'API Node', nodeType: 'api_node', config: { method: 'GET', url: '', headers: {} } },
  subgraph: {
    label: 'SubGraph Node',
    nodeType: 'subgraph_node',
    config: { ai_instance_id: '', input_mapping: {} },
  },
  input: {
    label: 'Input Node',
    nodeType: 'input_node',
    config: { prompt_at_runtime: false },
  },
  output: { label: 'Output Node', nodeType: 'output_node', config: {} },
}

const NODE_TYPE_TO_TEMPLATE_KEY: Record<string, string> = {
  llm_node: 'llm',
  tool_node: 'tool',
  note_node: 'note',
  script_node: 'script',
  sandbox_node: 'sandbox',
  hitl_node: 'hitl',
  merge_node: 'merge',
  api_node: 'api',
  subgraph_node: 'subgraph',
  input_node: 'input',
  output_node: 'output',
}

function cloneTemplate<T>(template: T): T {
  if (typeof structuredClone === 'function') {
    return structuredClone(template)
  }
  return JSON.parse(JSON.stringify(template)) as T
}

export function getInlineNodeTemplate(templateKey: string): InlineNodeTemplate | null {
  const template = INLINE_NODE_TEMPLATES[templateKey]
  if (!template) return null
  return cloneTemplate(template)
}

export function getInlineNodeTemplateByNodeType(nodeType: string): InlineNodeTemplate | null {
  const key = NODE_TYPE_TO_TEMPLATE_KEY[nodeType]
  if (!key) return null
  return getInlineNodeTemplate(key)
}

export function getDefaultLogicNodeConfig(nodeType: string): Record<string, unknown> {
  return getInlineNodeTemplateByNodeType(nodeType)?.config || {}
}
