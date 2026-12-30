export type SkillSourceKind = 'managed' | 'user' | 'project' | 'mcp' | 'system' | string
export type SkillExecutionMode = 'inline' | 'fork' | string

export type SkillActorKind = 'ai' | 'owner_user' | 'system' | 'external' | 'unknown' | string
export type SkillCreationOrigin =
  | 'ai_authored'
  | 'owner_user_authored'
  | 'system_bundled'
  | 'external_imported'
  | 'file_package'
  | 'legacy_unknown'
  | string

export interface SkillActorAttribution {
  kind: SkillActorKind
  id?: string | null
  display_name: string
}

export interface SkillProvenance {
  source?: string | null
  source_url?: string | null
  source_revision?: string | null
  archive_sha256?: string | null
}

export interface SkillAuthorship {
  creation_origin: SkillCreationOrigin
  creator: SkillActorAttribution
  last_modified_by?: SkillActorAttribution | null
  installed_by?: SkillActorAttribution | null
  provenance?: SkillProvenance | null
  verified: boolean
}

export interface SkillUsageExample {
  title: string
  prompt: string
}

export interface SkillFrontmatterContract {
  usage_examples?: SkillUsageExample[]
  name?: string | null
  description?: string | null
  when_to_use?: string | null
  allowed_tools?: string[]
  'allowed-tools'?: string[]
  argument_hint?: string | null
  'argument-hint'?: string | null
  arguments?: string[]
  context?: SkillExecutionMode
  model?: string | null
  effort?: string | number | null
  version?: string | null
  user_invocable?: boolean
  'user-invocable'?: boolean
  disable_model_invocation?: boolean
  'disable-model-invocation'?: boolean
  paths?: string[]
  hooks?: Record<string, unknown> | null
  agent?: string | null
  shell?: 'bash' | 'powershell' | string | null
  [key: string]: unknown
}

export interface UserSkill {
  usage_examples?: SkillUsageExample[]
  skill_id: string
  user_id?: string
  name: string
  display_name?: string | null
  description?: string | null
  when_to_use?: string | null
  category?: string
  tags?: string[]
  frontmatter?: SkillFrontmatterContract | Record<string, unknown>
  body?: string
  source_kind?: SkillSourceKind
  source_ref?: string | null
  version?: string | null
  priority?: number
  is_active?: boolean
  usage_count?: number
  created_at?: string
  updated_at?: string
  authorship?: SkillAuthorship
  [key: string]: unknown
}

export interface UserSkillListResponse {
  skills: UserSkill[]
  total: number
}

export interface SkillRatingRecord {
  name: string
  rater_kind: 'owner_user' | 'ai' | string
  rater_id?: string | null
  verdict: 'like' | 'dislike' | null | string
  revision?: string | null
  note?: string | null
  note_is_untrusted_data?: boolean
  created_at?: string | null
  updated_at?: string | null
}

export interface SkillRatingSummaryItem {
  name: string
  like: number
  dislike: number
  owner_verdict: 'like' | 'dislike' | null
  ai_verdicts: Array<{ rater_id?: string | null; verdict: string; updated_at?: string | null }>
}

export interface SkillRatingSummaryResponse { items: SkillRatingSummaryItem[] }

export interface SkillRatingListResponse { items: SkillRatingRecord[]; limit: number; name: string | null }

export interface SkillCommentReactionSummary {
  like: number
  dislike: number
  emoji: Record<string, number>
  mine: string[]
}

export interface SkillCommentRecord {
  comment_id: string
  name: string
  parent_id?: string | null
  author_kind: 'owner_user' | 'ai' | string
  author_id?: string | null
  author_name: string
  author_avatar_url?: string | null
  processor_id?: string | null
  processor_name?: string | null
  model_name?: string | null
  body: string
  body_is_untrusted_data?: boolean
  verdict?: 'like' | 'dislike' | null
  source?: 'comment' | 'rating' | string
  created_at?: string | null
  updated_at?: string | null
  reactions: SkillCommentReactionSummary
  reply_count: number
}

export interface SkillCommentListResponse {
  items: SkillCommentRecord[]
  limit: number
  name: string | null
  emoji_reactions: string[]
}

export interface SkillCommentReactionResponse {
  comment_id: string
  reaction: string | null
  removed: boolean
}

export interface SkillCommentDeleteResponse {
  comment_id: string
  removed: boolean
  removed_replies?: number
}

export interface SkillIconRecord {
  name: string
  icon_url: string | null
  updated_at?: string | null
  removed?: boolean
}

export interface SkillIconListResponse {
  items: SkillIconRecord[]
  name: string | null
}

export interface AvailableSkill {
  usage_examples?: SkillUsageExample[]
  name: string
  display_name?: string | null
  description?: string | null
  when_to_use?: string | null
  source_kind: SkillSourceKind
  source_ref?: string | null
  /** Account-scoped presentation icon; never part of the runtime manifest. */
  icon_url?: string | null
  frontmatter?: SkillFrontmatterContract | Record<string, unknown>
  body?: string | null
  mode?: SkillExecutionMode | null
  argument_hint?: string | null
  arguments?: string[]
  version?: string | null
  category?: string | null
  authorship?: SkillAuthorship
  tags?: string[]
  work_domains?: string[]
  [key: string]: unknown
}

export interface AvailableSkillWorkDomainFacet {
  id: string
  label: string
  label_en: string
  description: string
  description_en: string
  count: number
}

export interface AvailableSkillCategoryGroup {
  category: string
  skill_names: string[]
  total: number
}

export interface AvailableSkillCreatorGroup {
  key: string
  display_name: string
  kind: SkillActorKind
  skill_names: string[]
  total: number
}

export interface AvailableSkillListResponse {
  skills: AvailableSkill[]
  total: number
  sources?: Record<string, number>
  categories?: Record<string, number>
  groups?: AvailableSkillCategoryGroup[]
  creators?: AvailableSkillCreatorGroup[]
  work_domains?: AvailableSkillWorkDomainFacet[]
}

export type SkillPackageAvailability = 'directory' | 'virtual' | 'unsupported'
export type SkillPackageEntryKind = 'directory' | 'file'
export type SkillPackageReadStatus = 'directory' | 'text' | 'binary' | 'too_large' | 'unsupported'

export interface AvailableSkillPackageEntry {
  path: string
  name: string
  kind: SkillPackageEntryKind
  size_bytes?: number | null
  media_type?: string | null
  read_status: SkillPackageReadStatus
}

export interface AvailableSkillPackage {
  skill_name: string
  source_kind: SkillSourceKind
  availability: SkillPackageAvailability
  virtual: boolean
  entries: AvailableSkillPackageEntry[]
  truncated: boolean
  max_entries: number
  max_depth: number
  text_max_bytes: number
  unsupported_reason?: string | null
}

export interface AvailableSkillPackageFile {
  skill_name: string
  source_kind: SkillSourceKind
  availability: SkillPackageAvailability
  virtual: boolean
  path: string
  name: string
  size_bytes: number
  media_type: string
  encoding?: 'utf-8' | string | null
  content?: string | null
  read_status: SkillPackageReadStatus
  unsupported_reason?: string | null
}

export interface CreateUserSkillData {
  usage_examples?: SkillUsageExample[]
  name: string
  display_name?: string | null
  description?: string | null
  when_to_use?: string | null
  category?: string
  tags?: string[]
  frontmatter?: SkillFrontmatterContract | Record<string, unknown>
  body?: string
  source_kind?: SkillSourceKind
  source_ref?: string | null
  version?: string | null
  priority?: number
}

export interface UpdateUserSkillData {
  usage_examples?: SkillUsageExample[]
  display_name?: string | null
  description?: string | null
  when_to_use?: string | null
  category?: string | null
  tags?: string[] | null
  frontmatter?: SkillFrontmatterContract | Record<string, unknown> | null
  body?: string | null
  source_ref?: string | null
  version?: string | null
  priority?: number | null
  is_active?: boolean | null
}

export interface ProcessorSkillProfileConfig {
  enabled?: boolean
  allowed_skills?: string[]
  source_priority?: SkillSourceKind[]
  auto_invoke?: boolean
  path_activation?: boolean
  execution_modes?: {
    inline?: boolean
    fork?: boolean
    [key: string]: unknown
  }
  max_catalog_tokens_ratio?: number
  shell_policy?: Record<string, unknown>
  tool_permission_overlay?: Record<string, unknown>
  [key: string]: unknown
}

export interface ProcessorSkillBindingResponse {
  success: boolean
  processor_id: string
  skills: ProcessorSkillProfileConfig
}

export type ProcessorSkillBulkBindingMode = 'enable' | 'disable' | 'replace'

export interface ProcessorSkillBulkBindingResponse extends ProcessorSkillBindingResponse {
  mode: ProcessorSkillBulkBindingMode
  affected: string[]
}
