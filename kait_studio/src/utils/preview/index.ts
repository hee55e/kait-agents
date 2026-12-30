/**
 * Preview Module
 *
 * Common HTML builder for browser preview functionality
 * Used by ArtifactRenderer and ProjectRenderer
 *
 * @module utils/preview
 */

// Types
export type {
  PreviewOptions,
  LibraryConfig,
  BundledFile,
  InfoPreviewOptions,
} from './types'

// Console Capture
export { CONSOLE_CAPTURE_SCRIPT } from './consoleCapture'
export {
  PREVIEW_NAVIGATION_GUARD_SCRIPT,
  buildPreviewNavigationGuardScript,
  buildPreviewNavigationGuardSource,
  injectPreviewNavigationGuardHtml,
} from './navigationGuard'

// CDN Scripts
export { CDN_SCRIPTS, getCdnScripts } from './cdnScripts'

// Fallbacks
export { FALLBACK_DEFINITIONS } from './fallbacks'

// Code Cleaning
export {
  cleanCodeForBrowser,
  extractComponentNames,
  getDefinedComponentNames,
  orderDefinedComponentNames,
  getPreferredComponentNames,
  normalizeCodeForPreview,
  detectLibraries,
  hasUnsupportedDependencies,
} from './codeClean'

// Builders
export {
  buildReactPreviewHtml,
  buildSimpleReactPreviewHtml,
  buildHtmlPreviewHtml,
  buildUnstyledHtmlPreviewHtml,
  buildSvgPreviewHtml,
  buildMermaidPreviewHtml,
  buildMarkdownPreviewHtml,
  buildInfoPreviewHtml,
  buildUnsupportedPreviewHtml,
} from './builders'

// React Artifact Runtime
export type {
  ReactArtifactDiagnostic,
  ReactArtifactRuntimeAnalysis,
  ReactArtifactRuntimeKind,
  SandpackArtifactConfig,
} from './reactArtifactRuntime'
export { analyzeReactArtifactRuntime } from './reactArtifactRuntime'
