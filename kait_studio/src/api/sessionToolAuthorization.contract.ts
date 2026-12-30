import type {
  ToolAuthorizationEffect,
  ToolAuthorizationEquivalentRestriction,
  ToolAuthorizationEquivalentTarget,
  ToolAuthorizationRule,
} from './executorConfig.contract'

export interface SessionToolAuthorizationDocument {
  schema: 'kait.session-tool-authorization.v1'
  schema_version: 1
  revision: number
  rules: ToolAuthorizationRule[]
  digest: string
  updated_at: string | null
  updated_by_user_id: string | null
}

export interface SessionToolAuthorizationDocumentResponse {
  document: SessionToolAuthorizationDocument
}

export interface SessionToolAuthorizationUpdateRequest {
  expected_revision: number
  rules: ToolAuthorizationRule[]
}

export interface SessionToolAuthorizationEffectiveRequest {
  connector_instance_id?: string
  tool_name: string
  action?: string
}

export interface SessionToolAuthorizationEffectiveResponse {
  effect: ToolAuthorizationEffect
  matched_scope: string
  rule: ToolAuthorizationRule | null
  policy_source: 'session_override' | 'user_policy'
  user_policy_revision: number
  user_policy_digest: string
  session_policy_revision: number
  session_policy_digest: string
  session_matched_scope: string | null
  session_rule: ToolAuthorizationRule | null
  /** Set when a rule on an equivalent name tightened the decision (matched_scope/rule describe that rule). */
  equivalent_target?: ToolAuthorizationEquivalentTarget | null
  equivalent_restrictions?: ToolAuthorizationEquivalentRestriction[]
}
