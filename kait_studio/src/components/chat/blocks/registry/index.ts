/**
 * Segment Template Registry
 *
 * UTCP-like registry for block rendering templates.
 * Supports lazy loading, user preferences, and subtype routing.
 */
import { RegistryComponentLoader, type TemplateComponent } from './components'
import { createRegistryLogger, type RegistryLogger } from './debug'
import { manifests } from './imports'
import { buildManifestMap } from './manifests'
import {
  getUserPreferenceKey,
  resolveTemplateName,
  shouldApplyTemplatePreference,
} from './routing'
import type {
  BlockManifest,
  BlockProps,
  TemplateInfo,
  UserPreferences,
} from './types'

export type {
  BlockManifest,
  BlockProps,
  SubtypeRouting,
  TemplateConfig,
  TemplateInfo,
  UserPreferences,
} from './types'

class SegmentTemplateRegistry {
  private manifests: Map<string, BlockManifest>
  private componentLoader: RegistryComponentLoader
  private logger: RegistryLogger
  private userPreferences: UserPreferences
  private loaded: boolean

  constructor() {
    this.manifests = new Map()
    this.logger = createRegistryLogger()
    this.componentLoader = new RegistryComponentLoader({
      warn: (message, ...args) => this.logger.warn(String(message), ...args),
    })
    this.userPreferences = {}
    this.loaded = false
  }

  /**
   * Initialize registry (loads manifests).
   * Called automatically on first use, but can be called explicitly for eager loading.
   */
  init(): void {
    if (this.loaded) return

    this.manifests = buildManifestMap(
      manifests,
      (message) => this.logger.warn(message)
    )

    this.loaded = true
    this.logger.info(`[SegmentRegistry] Loaded ${this.manifests.size} block types`)
  }

  setUserPreferences(prefs: UserPreferences | null): void {
    this.userPreferences = prefs || {}
  }

  /**
   * Get the appropriate template component for a block.
   */
  getTemplate(blockType: string, block: BlockProps = {}): TemplateComponent {
    this.init()

    const manifest = this.manifests.get(blockType)
    if (!manifest) {
      return this.componentLoader.getFallback()
    }

    let templateName = resolveTemplateName(manifest, block)

    if (blockType === 'tool_call' && block.outputType) {
      this.logger.info('[SegmentRegistry] tool_call routing:', {
        outputType: block.outputType,
        templateName,
        hasArtifactData: !!block.artifactData,
        artifactDataKeys: block.artifactData ? Object.keys(block.artifactData) : [],
      })
    }

    const prefKey = getUserPreferenceKey(blockType, block, manifest)
    const subtypePreference = this.userPreferences[prefKey]
    const typePreference = this.userPreferences[blockType]
    if (subtypePreference && shouldApplyTemplatePreference(blockType, manifest, block, subtypePreference)) {
      templateName = subtypePreference
    } else if (typePreference && shouldApplyTemplatePreference(blockType, manifest, block, typePreference)) {
      templateName = typePreference
    }

    if (block.templateOverride && shouldApplyTemplatePreference(blockType, manifest, block, block.templateOverride)) {
      templateName = block.templateOverride
    }

    const templateConfig = manifest.templates?.[templateName]
    if (!templateConfig?.component) {
      this.logger.warn(`[SegmentRegistry] Template ${templateName} not found for ${blockType}`)
      return this.componentLoader.getFallback()
    }

    const folder = manifest._folder
    const componentFile = templateConfig.component.startsWith('./') ? templateConfig.component.slice(2) : templateConfig.component
    const componentPath = `../${folder}/${componentFile}`

    return this.componentLoader.loadComponent(componentPath)
  }

  async preloadTypes(blockTypes: string[]): Promise<void> {
    this.init()
    await this.componentLoader.preloadTypes(blockTypes, this.manifests)
  }

  async preloadCommon(): Promise<void> {
    await this.preloadTypes([
      'tool_call',
      'error',
      'processor_start',
      'native_tool_call',
      'hitl_request',
      'parallel_container',
      'perception_log',
      'tool_output',
      'visual_block',
    ])
  }

  hasType(blockType: string): boolean {
    this.init()
    return this.manifests.has(blockType)
  }

  listTypes(): string[] {
    this.init()
    return Array.from(this.manifests.keys())
  }

  getAvailableTemplates(blockType: string): TemplateInfo[] {
    this.init()
    const manifest = this.manifests.get(blockType)
    if (!manifest?.templates) return []

    return Object.entries(manifest.templates).map(([name, config]) => ({
      name,
      label: config.label || name,
      description: config.description,
      isDefault: config.default || false,
      features: config.features || [],
    }))
  }

  getManifest(blockType: string): BlockManifest | null {
    this.init()
    return this.manifests.get(blockType) || null
  }

  clearCache(): void {
    this.componentLoader.clearCache()
  }
}

export const segmentRegistry = new SegmentTemplateRegistry()
segmentRegistry.init()

export default segmentRegistry
