/**
 * Intent Props - Generative Atomic UI Type System
 *
 * Intent-based props for AI-interpretable UI components.
 * These props describe WHAT a component does, not HOW it looks,
 * allowing the Generative UI system to select appropriate renderers.
 */

// ============================================================
// Core Intent Types
// ============================================================

/** Primary purpose of the component */
export type IntentPurpose =
  | 'input'       // Accepts user input
  | 'display'     // Shows information
  | 'action'      // Triggers an action
  | 'navigation'  // Navigates to another view
  | 'feedback'    // Shows feedback/status

/** Domain context for the component */
export type IntentDomain =
  | 'llm'         // LLM/AI related
  | 'tool'        // Tool execution
  | 'graph'       // Graph structure
  | 'data'        // Data manipulation
  | 'system'      // System settings
  | 'user'        // User preferences

/** Interaction pattern */
export type IntentInteraction =
  | 'select'      // Select from options
  | 'input'       // Free text input
  | 'toggle'      // Binary on/off
  | 'range'       // Numeric range slider
  | 'complex'     // Complex nested data (JSON, etc.)
  | 'code'        // Code editing
  | 'multiselect' // Multiple selection
  | 'search'      // Search/filter

/** Urgency/importance level */
export type IntentUrgency =
  | 'critical'    // Must be addressed now
  | 'high'        // Important, should address soon
  | 'normal'      // Standard priority
  | 'low'         // Optional/secondary

// ============================================================
// Intent Props Interface
// ============================================================

export interface IntentProps {
  /** Primary purpose of the component */
  purpose: IntentPurpose

  /** Domain context */
  domain?: IntentDomain

  /** Interaction pattern */
  interaction?: IntentInteraction

  /** Priority score (0-100+, higher = more important) */
  priority?: number

  /** Urgency level */
  urgency?: IntentUrgency

  /** Semantic description for AI interpretation */
  semantic?: string

  /** Related fields/components */
  relatedTo?: string[]

  /** Validation state */
  validation?: {
    required?: boolean
    valid?: boolean
    message?: string
  }
}

// ============================================================
// Field Intent Mapping
// ============================================================

/** Maps field types to their intent props */
export const FIELD_TYPE_INTENTS: Record<string, Partial<IntentProps>> = {
  text: {
    purpose: 'input',
    interaction: 'input',
  },
  textarea: {
    purpose: 'input',
    interaction: 'input',
  },
  select: {
    purpose: 'input',
    interaction: 'select',
  },
  number: {
    purpose: 'input',
    interaction: 'range',
  },
  boolean: {
    purpose: 'input',
    interaction: 'toggle',
  },
  json: {
    purpose: 'input',
    interaction: 'complex',
  },
  code: {
    purpose: 'input',
    interaction: 'code',
  },
  range: {
    purpose: 'input',
    interaction: 'range',
  },
  color: {
    purpose: 'input',
    interaction: 'select',
  },
}

/** Maps node types to domain */
export const NODE_TYPE_DOMAINS: Record<string, IntentDomain> = {
  llm_node: 'llm',
  tool_node: 'tool',
  processor_node: 'llm',
  api_node: 'data',
  script_node: 'data',
  hitl_node: 'user',
  merge_node: 'graph',
  subgraph_node: 'graph',
}

// ============================================================
// Intent Resolution Utilities
// ============================================================

/**
 * Resolve full intent props for a field
 */
export function resolveFieldIntent(
  fieldKey: string,
  fieldType: string,
  nodeType: string,
  isRequired: boolean,
  hasValue: boolean,
  priority: number
): IntentProps {
  const baseIntent = FIELD_TYPE_INTENTS[fieldType] ?? { purpose: 'input', interaction: 'input' }
  const domain = NODE_TYPE_DOMAINS[nodeType] ?? 'data'

  // Determine urgency based on required + empty state
  let urgency: IntentUrgency = 'normal'
  if (isRequired && !hasValue) {
    urgency = 'critical'
  } else if (isRequired) {
    urgency = 'high'
  } else if (priority > 100) {
    urgency = 'high'
  }

  return {
    ...baseIntent,
    domain,
    priority,
    urgency,
    validation: {
      required: isRequired,
      valid: !isRequired || hasValue,
    },
  } as IntentProps
}

/**
 * Get semantic description for a field
 */
export function getFieldSemantic(fieldKey: string, nodeType: string): string {
  const semantics: Record<string, Record<string, string>> = {
    llm_node: {
      model: 'AI model that powers the language understanding',
      system_prompt: 'Instructions that define AI behavior and personality',
      temperature: 'Controls creativity vs consistency in responses',
      max_tokens: 'Maximum length of generated response',
    },
    tool_node: {
      tool_name: 'External tool or API to execute',
      tool_config: 'Parameters and settings for tool execution',
    },
    api_node: {
      url: 'Endpoint URL for the API request',
      method: 'HTTP method for the request',
      headers: 'Request headers for authentication and content type',
      body: 'Request payload data',
    },
  }

  return semantics[nodeType]?.[fieldKey] ?? `${fieldKey} configuration`
}

