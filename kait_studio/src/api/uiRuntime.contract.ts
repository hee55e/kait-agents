import type { BackendViewportSlotType } from '../types/viewportSlotConvergence'

// ==================== File Browser Types ====================
export interface DirectoryListing {
  current_path: string
  parent_path: string | null
  directories: FileEntry[]
  files: FileEntry[]
  items?: FileEntry[]
  total_items: number
  returned_count?: number
  pagination?: DirectoryPagination
}

export interface FileEntry {
  name: string
  path: string
  is_dir: boolean
  is_file?: boolean
  size?: number
  modified?: string
}

export interface DirectoryPagination {
  offset: number
  limit: number
  has_more: boolean
  page: number
  total_pages: number
}

export interface ListDirectoryOptions {
  limit?: number
  offset?: number
  page?: number
  page_size?: number
  include_hidden?: boolean
  sort_by?: 'name' | 'size' | 'modified' | 'none'
  sort_order?: 'asc' | 'desc'
  group_directories?: boolean
  include_size?: boolean
  include_mtime?: boolean
}

export interface PathValidation {
  valid: boolean
  is_dir: boolean
  is_file: boolean
  absolute_path: string
}

export interface FileContent {
  content: string
  path: string
  size: number
  encoding: string
}

export interface ReadFileRawOptions {
  noCache?: boolean
}

export interface ReadFilePreviewPdfOptions {
  noCache?: boolean
}

export interface WriteFileResult {
  success: boolean
  path: string
  size: number
}

export interface CreateFileResult {
  success: boolean
  path: string
  name: string
}

export interface DeleteItemResult {
  success: boolean
  path: string
}

export interface RenameItemResult {
  success: boolean
  old_path: string
  new_path: string
  new_name: string
}

export interface CopyMoveResult {
  success: boolean
  source_path: string
  new_path: string
  action: 'copy' | 'move'
}

// ==================== Gallery Types ====================
export interface GalleryItem {
  id: string
  media_type: string
  source: string
  title?: string
  description?: string
  file_path?: string
  url?: string
  thumbnail_url?: string
  owner_user_id?: string | null
  owner_ai_instance_id?: string | null
  created_by_ai_instance_id?: string | null
  session_id?: string | null
  project_id?: string | null
  source_execution_id?: string | null
  asset_role?: string | null
  visibility?: string | null
  scope_kind?: string | null
  metadata?: Record<string, unknown>
  created_at: string
}

export interface GalleryItemsResponse {
  success: boolean
  items: GalleryItem[]
  total: number
  media_type: string
  source: string | null
  stats?: GalleryStats | null
}

export interface GalleryStats {
  total_items: number
  by_type: Record<string, number>
  by_source: Record<string, number>
}

export interface GallerySource {
  id: string
  name: string
  type: string
  category: string
}

export interface GallerySourcesResponse {
  sources: GallerySource[]
}


export interface GalleryScopeParams {
  aiInstanceId?: string | null
  includeLegacyUnscoped?: boolean
  includeProfileAssets?: boolean
}

export interface GalleryItemsParams extends GalleryScopeParams {
  mediaType?: string
  source?: string | null
  search?: string | null
  limit?: number
  offset?: number
}

export interface UploadImageResult {
  success: boolean
  image_id: string
  local_path: string
  message: string
  url?: string
}

export interface UploadIdentityImageResult {
  url: string
  filename: string
}

export interface DownloadImageResult {
  success: boolean
  image_id: string
  local_path: string
  message: string
}

// ==================== Link Preview Types ====================
export interface LinkPreviewData {
  url: string
  title?: string
  description?: string
  image?: string
  site_name?: string
  favicon?: string
  og_type?: string
  video?: string
  author?: string
  published_time?: string
}

export interface LinkPreviewStats {
  total_entries: number
  valid_entries: number
  error_entries: number
  in_flight_requests: number
  max_cache_size: number
}

// ==================== Viewport Types ====================
export type ViewportSlotType = BackendViewportSlotType

export interface ViewportCreateOptions {
  sessionId?: string | null
}

export interface ViewportSession {
  session_id: string
  slot_type: ViewportSlotType
  stream_url: string
  status: string
  config?: Record<string, unknown>
  state?: Record<string, unknown>
  created_at?: string
  user_id?: string | null
  owner_id?: string | null
  owner_profile_id?: string | null
  bound_ai_id?: string | null
  spatial_mode?: 'dock' | 'canvas' | null
  authority_profile?: 'collaborative_shell' | 'autonomous_terminal' | null
  authority_owner_kind?: 'human_owned' | 'ai_owned' | null
  semantic_owner_id?: string | null
  operator_ai_id?: string | null
  handoff_policy?: 'handoff_required' | 'operator_sticky' | null
  interrupt_policy?: 'user_preemptible' | 'explicit_interrupt_only' | null
}

export interface ViewportActionResult {
  success: boolean
  action?: string
  result?: Record<string, unknown>
  data?: unknown
  error?: string
}

export interface ViewportListResponse {
  sessions: ViewportSession[]
  count: number
}

export interface ViewportAppSummary {
  app_id: string
  title: string
  type: string
  version: number
  persisted_at?: string | null
  created_at?: string | null
  viewport_id?: string | null
}

export interface ViewportAppDetail extends ViewportAppSummary {
  code: string
  styles: string
  language: string
}

export interface ViewportAppVersionSummary {
  version: number
  persisted_at?: string | null
  title: string
  is_current: boolean
}

export interface ViewportAppVersionsResponse {
  app_id: string
  current_version: number
  versions: ViewportAppVersionSummary[]
}

export interface ViewportAppVersionDetail extends ViewportAppDetail {
  current_version: number
}

export interface ViewportAppListResponse {
  apps: ViewportAppSummary[]
  count: number
  total_count: number
}

export interface ViewportAppDeleteResponse {
  success: boolean
  status: 'deleted'
  app_id: string
}

export interface ViewportAppCaptureSnapshot {
  app_id: string
  version: number
  current_version: number
  type: string
  title: string
  code: string
  styles: string
  language: string
  persisted_at?: string | null
  viewport_id?: string | null
  requested_viewport: {
    width: number
    height: number
    full_page: boolean
  }
}


export interface ViewportTerminalSession {
  session_id: string
  owner_profile_id?: string | null
  bound_ai_id?: string | null
  terminal_id?: string | null
  viewport_status: string
  runtime_status?: string | null
  is_alive?: boolean | null
  connected_clients?: number | null
  shell?: string | null
  cwd?: string | null
  cols?: number | null
  rows?: number | null
  exit_code?: number | null
  created_at?: string | null
  updated_at?: string | null
  last_activity?: number | null
}

export interface ViewportRuntimeOrphanTerminal {
  terminal_id: string
  runtime_status?: string | null
  is_alive?: boolean | null
  connected_clients?: number | null
  shell?: string | null
  cwd?: string | null
  cols?: number | null
  rows?: number | null
  exit_code?: number | null
  last_activity?: number | null
}

export interface ViewportShellCommandRunner {
  command_id: string
  status: string
  effective_status: string
  command_text?: string | null
  cwd?: string | null
  exit_code?: number | null
  command_success?: boolean | null
  owner_instance_id?: string | null
  lease_expires_at?: number | null
  lease_stale?: boolean
  started_at?: number | null
  finished_at?: number | null
  updated_at?: number | null
  last_activity?: number | null
}

export interface ViewportTerminalSessionsResponse {
  sessions: ViewportTerminalSession[]
  viewport_total: number
  viewport_running: number
  runtime_total: number
  runtime_alive: number
  linked_runtime_total: number
  orphan_runtime_total: number
  runtime_orphans?: ViewportRuntimeOrphanTerminal[]
  shell_commands?: ViewportShellCommandRunner[]
  shell_command_total?: number
  shell_command_running?: number
  shell_command_stale?: number
}

// ==================== Plugin Types ====================
export interface PluginInfo {
  type_name: string
  display_name?: string
  description?: string
  version?: string
  is_plugin: boolean
  source_path?: string
  category?: string
}

export interface PluginsResponse {
  handlers: PluginInfo[]
  directs: PluginInfo[]
  filters: PluginInfo[]
}

export interface PluginPathResponse {
  success: boolean
  message: string
  discovered: number
  synced_filters?: number
  seeded_filters?: number
}

export interface PluginPathsResponse {
  paths: string[]
}
