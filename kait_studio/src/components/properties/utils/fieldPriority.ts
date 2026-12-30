/**
 * Field Priority System
 *
 * AI-driven field prioritization for Generative Atomic UI.
 * Dynamically calculates which fields are most relevant based on:
 * - Node type context
 * - Field requirements (required vs optional)
 * - Current field values (empty required fields get boosted)
 * - User interaction patterns
 *
 * The system selects the top N most relevant fields to display,
 * with remaining fields accessible via "Show more" expansion.
 */

// ============================================================
// Types
// ============================================================

export interface FieldDefinition {
  key: string
  label: string
  type: 'text' | 'textarea' | 'select' | 'number' | 'boolean' | 'json' | 'code' | 'color' | 'range'
  required?: boolean
  description?: string
  placeholder?: string
  options?: Array<{ value: string; label: string }>
  defaultValue?: unknown
  category?: string
  group?: string
}

export interface PriorityContext {
  nodeType: string
  nodeData: Record<string, unknown>
  field: FieldDefinition
  recentlyEdited?: string[]
  userPreferences?: Record<string, number>
}

export interface PriorityRule {
  id: string
  description: string
  condition: (ctx: PriorityContext) => boolean
  boost: number
}

export interface PrioritizedField extends FieldDefinition {
  priority: number
  matchedRules: string[]
}

// ============================================================
// Priority Rules
// ============================================================

/**
 * Default priority rules for field ranking
 * Higher boost = more important
 */
export const DEFAULT_PRIORITY_RULES: PriorityRule[] = [
  // Required fields always important
  {
    id: 'required',
    description: 'Required fields get priority',
    condition: (ctx) => ctx.field.required === true,
    boost: 100,
  },

  // Empty required fields are urgent
  {
    id: 'required-empty',
    description: 'Empty required fields are urgent',
    condition: (ctx) => {
      if (!ctx.field.required) return false
      const value = ctx.nodeData[ctx.field.key]
      return value === undefined || value === null || value === ''
    },
    boost: 200,
  },

  // LLM Node specific priorities
  {
    id: 'llm-model',
    description: 'Model selection is primary for LLM nodes',
    condition: (ctx) =>
      ctx.nodeType === 'llm_node' && ctx.field.key === 'model',
    boost: 150,
  },
  {
    id: 'llm-system-prompt',
    description: 'System prompt is key for LLM behavior',
    condition: (ctx) =>
      ctx.nodeType === 'llm_node' && ctx.field.key === 'system_prompt',
    boost: 140,
  },
  {
    id: 'llm-temperature',
    description: 'Temperature controls creativity',
    condition: (ctx) =>
      ctx.nodeType === 'llm_node' && ctx.field.key === 'temperature',
    boost: 80,
  },

  // Tool Node specific priorities
  {
    id: 'tool-name',
    description: 'Tool name is primary for tool nodes',
    condition: (ctx) =>
      ctx.nodeType === 'tool_node' && ctx.field.key === 'tool_name',
    boost: 150,
  },
  {
    id: 'tool-config',
    description: 'Tool configuration is essential',
    condition: (ctx) =>
      ctx.nodeType === 'tool_node' && ctx.field.key === 'tool_config',
    boost: 120,
  },

  // Processor Node specific priorities
  {
    id: 'processor-id',
    description: 'Processor ID links to the processor unit',
    condition: (ctx) =>
      ctx.nodeType === 'processor_node' && ctx.field.key === 'processor_id',
    boost: 150,
  },

  // API Node specific priorities
  {
    id: 'api-url',
    description: 'URL is primary for API nodes',
    condition: (ctx) =>
      ctx.nodeType === 'api_node' && ctx.field.key === 'url',
    boost: 150,
  },
  {
    id: 'api-method',
    description: 'HTTP method is essential for API nodes',
    condition: (ctx) =>
      ctx.nodeType === 'api_node' && ctx.field.key === 'method',
    boost: 140,
  },

  // Script Node specific priorities
  {
    id: 'script-code',
    description: 'Script code is the main content',
    condition: (ctx) =>
      ctx.nodeType === 'script_node' && ctx.field.key === 'code',
    boost: 150,
  },

  // Common field patterns
  {
    id: 'name-label',
    description: 'Name/label fields help identification',
    condition: (ctx) =>
      ['name', 'label', 'title'].includes(ctx.field.key.toLowerCase()),
    boost: 90,
  },
  {
    id: 'description',
    description: 'Description helps understanding',
    condition: (ctx) =>
      ctx.field.key.toLowerCase().includes('description'),
    boost: 60,
  },

  // Recently edited fields get priority (user intent)
  {
    id: 'recently-edited',
    description: 'Recently edited fields stay visible',
    condition: (ctx) =>
      ctx.recentlyEdited?.includes(ctx.field.key) ?? false,
    boost: 70,
  },

  // User preference boost
  {
    id: 'user-preference',
    description: 'User-preferred fields',
    condition: (ctx) =>
      (ctx.userPreferences?.[ctx.field.key] ?? 0) > 0,
    boost: 50, // Base boost, actual value comes from userPreferences
  },
]

// ============================================================
// Priority Calculator
// ============================================================

/**
 * Calculate priority score for a single field
 */
export function calculateFieldPriority(
  field: FieldDefinition,
  nodeType: string,
  nodeData: Record<string, unknown>,
  recentlyEdited?: string[],
  userPreferences?: Record<string, number>,
  customRules?: PriorityRule[]
): PrioritizedField {
  const ctx: PriorityContext = {
    nodeType,
    nodeData,
    field,
    recentlyEdited,
    userPreferences,
  }

  const rules = customRules ?? DEFAULT_PRIORITY_RULES
  let priority = 0
  const matchedRules: string[] = []

  for (const rule of rules) {
    if (rule.condition(ctx)) {
      // Special handling for user preference boost
      if (rule.id === 'user-preference' && userPreferences?.[field.key]) {
        priority += userPreferences[field.key]
      } else {
        priority += rule.boost
      }
      matchedRules.push(rule.id)
    }
  }

  return {
    ...field,
    priority,
    matchedRules,
  }
}

/**
 * Calculate priorities for all fields and return sorted by priority
 */
export function prioritizeFields(
  fields: FieldDefinition[],
  nodeType: string,
  nodeData: Record<string, unknown>,
  options?: {
    recentlyEdited?: string[]
    userPreferences?: Record<string, number>
    customRules?: PriorityRule[]
  }
): PrioritizedField[] {
  const { recentlyEdited, userPreferences, customRules } = options ?? {}

  const prioritized = fields.map((field) =>
    calculateFieldPriority(
      field,
      nodeType,
      nodeData,
      recentlyEdited,
      userPreferences,
      customRules
    )
  )

  // Sort by priority (descending)
  return prioritized.sort((a, b) => b.priority - a.priority)
}

/**
 * Get top N priority fields for display
 */
export function getTopPriorityFields(
  fields: FieldDefinition[],
  nodeType: string,
  nodeData: Record<string, unknown>,
  maxVisible: number = 3,
  options?: {
    recentlyEdited?: string[]
    userPreferences?: Record<string, number>
    customRules?: PriorityRule[]
  }
): {
  visible: PrioritizedField[]
  hidden: PrioritizedField[]
} {
  const prioritized = prioritizeFields(fields, nodeType, nodeData, options)

  return {
    visible: prioritized.slice(0, maxVisible),
    hidden: prioritized.slice(maxVisible),
  }
}

// ============================================================
// Node Type Field Definitions
// ============================================================

/**
 * Get standard field definitions for a node type
 * This serves as a fallback when fields aren't explicitly defined
 */
export function getFieldsForNodeType(nodeType: string): FieldDefinition[] {
  const commonFields: FieldDefinition[] = [
    { key: 'name', label: 'Name', type: 'text', required: false },
    { key: 'description', label: 'Description', type: 'textarea', required: false },
  ]

  switch (nodeType) {
    case 'llm_node':
      return [
        { key: 'model', label: 'Model', type: 'select', required: true },
        { key: 'system_prompt', label: 'System Prompt', type: 'textarea', required: false },
        { key: 'temperature', label: 'Temperature', type: 'range', required: false, defaultValue: 0.7 },
        { key: 'max_tokens', label: 'Max Tokens', type: 'number', required: false },
        { key: 'enable_tool_recursion', label: 'Tool Recursion', type: 'boolean', required: false },
        ...commonFields,
      ]

    case 'tool_node':
      return [
        { key: 'tool_name', label: 'Tool', type: 'select', required: true },
        { key: 'tool_config', label: 'Configuration', type: 'json', required: false },
        ...commonFields,
      ]

    case 'processor_node':
      return [
        { key: 'processor_id', label: 'Processor', type: 'select', required: true },
        ...commonFields,
      ]

    case 'api_node':
      return [
        { key: 'url', label: 'URL', type: 'text', required: true },
        { key: 'method', label: 'Method', type: 'select', required: true, options: [
          { value: 'GET', label: 'GET' },
          { value: 'POST', label: 'POST' },
          { value: 'PUT', label: 'PUT' },
          { value: 'DELETE', label: 'DELETE' },
          { value: 'PATCH', label: 'PATCH' },
        ]},
        { key: 'headers', label: 'Headers', type: 'json', required: false },
        { key: 'body', label: 'Body', type: 'json', required: false },
        ...commonFields,
      ]

    case 'script_node':
      return [
        { key: 'code', label: 'Code', type: 'code', required: true },
        { key: 'language', label: 'Language', type: 'select', required: false, options: [
          { value: 'python', label: 'Python' },
          { value: 'javascript', label: 'JavaScript' },
        ]},
        ...commonFields,
      ]

    default:
      return commonFields
  }
}

