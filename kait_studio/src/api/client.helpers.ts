import type {
  UserToolTemplate,
} from './aiCore.contract'
import type { CustomTemplateRecord, TemplateCatalogEntry } from './templateCatalog.contract'
import type { UploadImageResult } from './uiRuntime.contract'

export interface DeleteConversationMessageResponse {
  deleted?: boolean
  success?: boolean
  deleted_count?: number
  delete_scope?: 'message' | 'turn'
  turn_deleted?: boolean
  message_id?: string
  session_id?: string | null
  message_type?: string
  deleted_session_compaction_summary?: boolean
  reason?: string
}

export interface RuntimeFlags {
  profile: string
  local_unrestricted_sandbox: boolean
  persisted?: boolean | null
  // Absent from older backends; only an explicit false blocks a branch.
  loopback_custom_connection_available?: boolean
  hosted_custom_connection_allowlist_configured?: boolean
  openai_siwc_available?: boolean
}

export interface RuntimeFlagsUpdate {
  local_unrestricted_sandbox: boolean
}

type GalleryUploadMediaType = 'image' | 'video' | 'audio'

export interface UploadGalleryVideoResult {
  success: boolean
  video_id: string
  local_path: string | null
  message: string
  url?: string
}

export interface UploadGalleryAudioResult {
  success: boolean
  audio_id: string
  local_path: string | null
  message: string
  url?: string
}

export type UploadGalleryMediaResult = UploadImageResult | UploadGalleryVideoResult | UploadGalleryAudioResult

export function inferGalleryUploadMediaType(file: File): GalleryUploadMediaType | null {
  const mime = (file.type || '').toLowerCase()
  const filename = (file.name || '').toLowerCase()

  if (mime.startsWith('image/')) return 'image'
  if (mime.startsWith('video/')) return 'video'
  if (mime.startsWith('audio/')) return 'audio'

  if (/\.(png|jpe?g|gif|webp|bmp|avif)$/i.test(filename)) return 'image'
  if (/\.(mp4|mov|webm|m4v|avi|mkv)$/i.test(filename)) return 'video'
  if (/\.(mp3|wav|ogg|m4a|aac|flac|opus)$/i.test(filename)) return 'audio'

  return null
}

export const TEMPLATE_CUSTOM_ID_PREFIX = 'custom:'
export const TEMPLATE_LEGACY_USER_TOOL_PREFIX = 'legacy:user_tool_template:'

export function normalizeTemplateSlug(value: string): string {
  const normalized = String(value || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9가-힣._-]+/g, '-')
    .replace(/^-+|-+$/g, '')
  return normalized || `template-${Date.now().toString(36)}`
}

export function stripTemplateCatalogPrefix(templateId: string, prefix: string): string {
  return templateId.startsWith(prefix) ? templateId.slice(prefix.length) : templateId
}

function extractToolRefsFromTemplatePayload(payload: Record<string, unknown> | undefined): string[] {
  const refs = Array.isArray(payload?.tool_refs) ? payload.tool_refs : []
  const seen = new Set<string>()
  const result: string[] = []
  for (const ref of refs) {
    if (typeof ref !== 'string') continue
    const normalized = ref.trim()
    if (!normalized || seen.has(normalized)) continue
    seen.add(normalized)
    result.push(normalized)
  }
  return result
}

export function toUserToolTemplate(entry: TemplateCatalogEntry): UserToolTemplate {
  return {
    template_id: entry.template_id,
    name: entry.name,
    category: entry.category || 'general',
    description: entry.description,
    tool_names: extractToolRefsFromTemplatePayload(entry.payload),
    is_active: entry.status === 'active',
    created_at: entry.created_at,
    updated_at: entry.updated_at,
    scope: entry.scope,
    family: 'tool_combo',
    status: entry.status,
    source_kind: entry.source?.kind,
    source_ref: entry.source?.ref,
    payload_schema_version: entry.payload_schema_version,
    payload: entry.payload,
  }
}

export function toUserToolTemplateFromCustomRecord(record: CustomTemplateRecord): UserToolTemplate {
  return toUserToolTemplate({
    template_id: `custom:${record.template_id}`,
    scope: 'custom',
    family: 'tool_combo',
    name: record.name,
    slug: record.slug,
    description: record.description,
    category: record.category,
    tags: record.tags || [],
    status: record.status,
    payload_schema_version: record.payload_schema_version,
    payload: record.payload || {},
    source: { kind: 'custom_db', ref: record.template_id },
    materialization: { applies_to: ['processor_unit', 'llm_node'], mode: 'replace' },
    created_at: record.created_at,
    updated_at: record.updated_at,
  })
}
