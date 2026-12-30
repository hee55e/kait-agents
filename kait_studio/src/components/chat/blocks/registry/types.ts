/**
 * Shared types for Segment Template Registry.
 */

/**
 * Block props that can affect template routing
 */
export interface BlockProps {
  type?: string
  toolName?: string
  outputType?: string
  status?: string
  result?: unknown
  arguments?: Record<string, unknown>
  artifactData?: Record<string, unknown>
  templateOverride?: string
  [key: string]: unknown
}

/**
 * Template configuration from manifest
 */
export interface TemplateConfig {
  component: string
  label?: string
  description?: string
  default?: boolean
  features?: string[]
  match?: Record<string, string[]>
}

/**
 * Subtype routing configuration
 */
export interface SubtypeRouting {
  field: string
  routes?: Record<string, string>
  fallback_field?: string
  fallback_routes?: Record<string, string>
  status_routes?: Record<string, string>
}

/**
 * Manifest structure for a block type
 */
export interface BlockManifest {
  type?: string
  name?: string
  description?: string
  templates: Record<string, TemplateConfig>
  subtype_routing?: SubtypeRouting
  _path?: string
  _folder?: string
}

/**
 * Template info for settings UI
 */
export interface TemplateInfo {
  name: string
  label: string
  description?: string
  isDefault: boolean
  features: string[]
}

/**
 * User preferences for template selection
 */
export type UserPreferences = Record<string, string>
