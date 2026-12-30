/**
 * Backward-compatible facade entry for block registry.
 *
 * External imports should keep using './blocks/registry'.
 * Internal modular implementations live under './blocks/registry/*'.
 */
export { segmentRegistry } from './registry/index'
export type {
  BlockManifest,
  BlockProps,
  SubtypeRouting,
  TemplateConfig,
  TemplateInfo,
  UserPreferences,
} from './registry/index'
export { default } from './registry/index'
