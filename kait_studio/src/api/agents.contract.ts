export type AgentSourceKind = 'managed' | 'user' | 'project' | 'system' | string

export interface AvailableAgentType {
  name: string
  description?: string | null
  source_kind: AgentSourceKind
  source_ref?: string | null
  tools: string[]
  /** True when the definition omitted `tools` (inherits the parent's tools); false with an empty `tools` means no executable tool. */
  inherits_parent_tools?: boolean
  model?: string | null
  effort?: string | number | null
  approved: boolean
  /** Server-side run policy summary (permission_mode, hooks, memory, isolation, ...); never the body. */
  capabilities?: AgentTypeCapabilities
}

export interface AgentTypeCapabilities {
  /** Narrowing-only permission mode: 'ask_all' | 'deny_on_ask' | null. */
  permission_mode?: string | null
  /** Declared hook tools per lifecycle event (PreToolUse, PostToolUse, Stop). */
  hooks?: Record<string, Array<{ matcher?: string | null; tool: string }>>
  /** Scoped Corpus memory: 'user' | 'project' | 'local' | null. */
  memory?: string | null
  /** 'worktree' | null. */
  isolation?: string | null
  /** Run policy the worker turn is capped by. */
  model?: string | null
  effort?: string | number | null
  max_turns?: number | null
  /** Skills preloaded into the worker's first turn. */
  skills?: string[]
  /** Connector capability scopes the worker may reach. */
  connectors?: Array<{ connector: string; capabilities: string[]; actions?: string[] }>
  unsupported_settings?: string[]
  [key: string]: unknown
}

export interface AvailableAgentTypeListResponse {
  agent_types: AvailableAgentType[]
  total: number
  approved: number
  sources: Record<string, number>
  conflicts: string[]
  rejected_sources: string[]
}

export interface ProcessorAgentProfileConfig {
  enabled: boolean
  allowed_fork_agents: string[]
  /** Nesting depth a worker chain may reach (server default 3). */
  max_depth?: number
  /** Active worker executions per root conversation (server default 20). */
  max_concurrent_workers?: number
  /** Whether `spawn` may carry an inline definition (server default false). */
  allow_inline_definitions?: boolean
  /** Whether `spawn` runs detached unless the call says otherwise (server default false). */
  default_background?: boolean
}

export interface ProcessorAgentProfileResponse {
  processor_id: string
  agents: ProcessorAgentProfileConfig
}

export type ProcessorAgentBulkBindingMode = 'enable' | 'disable' | 'replace'

export interface ProcessorAgentBulkBindingResponse extends ProcessorAgentProfileResponse {
  success: boolean
  mode: ProcessorAgentBulkBindingMode
  affected: string[]
}
