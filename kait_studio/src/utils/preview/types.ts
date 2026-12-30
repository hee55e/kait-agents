/**
 * Preview Types
 *
 * Type definitions for the preview module
 */

export interface PreviewOptions {
  /** Combined code to execute (already cleaned) */
  code: string
  /** Additional CSS styles */
  styles?: string
  /** Base URL for resolving relative asset paths inside srcdoc iframes */
  baseUrl?: string
  /** Libraries to load */
  libraries?: LibraryConfig
  /** Title for the preview */
  title?: string
}

export interface SimpleReactPreviewOptions {
  /** Transpiled runtime JavaScript to execute in the preview iframe */
  runtimeCode: string
  /** Preferred component names for fallback auto-render */
  componentNames: string[]
  /** Whether the preview shell should auto-mount a detected component */
  autoRender?: boolean
  /** Additional CSS styles */
  styles?: string
  /** Base URL for resolving relative asset paths inside srcdoc iframes */
  baseUrl?: string
  /** Title for the preview */
  title?: string
}

export interface LibraryConfig {
  threeJs?: boolean
  recharts?: boolean
  lucide?: boolean
  framerMotion?: boolean
  zustand?: boolean
  tailwind?: boolean
}

export interface BundledFile {
  name: string
  content: string
  path: string
}

export interface InfoPreviewOptions {
  title: string
  subtitle: string
  details?: string
}
