import { lazy, type ComponentType, type LazyExoticComponent } from 'react'
import { createRegistryLogger } from './debug'
import type { BlockManifest } from './types'
import {
  CRITICAL_TYPES,
  componentImports,
  eagerComponents,
  type ModuleWithDefault,
} from './imports'

type LazyComponent = LazyExoticComponent<ComponentType<unknown>>
export type TemplateComponent = LazyComponent | ComponentType<unknown>

type LazyFactory = (factory: () => Promise<{ default: ComponentType<unknown> }>) => LazyComponent
type FallbackImporter = () => Promise<{ default: ComponentType<unknown> }>

function componentFromModule(module: ModuleWithDefault): ComponentType<unknown> {
  return (module.default || module) as ComponentType<unknown>
}

export interface RegistryComponentLoaderDeps {
  componentImports: Record<string, () => Promise<ModuleWithDefault>>
  eagerComponents: Record<string, ModuleWithDefault>
  criticalTypes: Set<string>
  createLazy: LazyFactory
  importFallback: FallbackImporter
  warn: (...args: unknown[]) => void
}

function buildLoaderDeps(
  overrides: Partial<RegistryComponentLoaderDeps> = {}
): RegistryComponentLoaderDeps {
  const logger = createRegistryLogger()

  return {
    componentImports,
    eagerComponents,
    criticalTypes: CRITICAL_TYPES,
    createLazy: lazy as unknown as LazyFactory,
    importFallback: () =>
      import('../common/UnknownBlock') as Promise<{ default: ComponentType<unknown> }>,
    warn: (message: unknown, ...args: unknown[]) => logger.warn(String(message), ...args),
    ...overrides,
  }
}

function normalizeRelativePath(path: string): string {
  const parts = path.split('/')
  const stack: string[] = []
  for (const part of parts) {
    if (part === '.' || part === '') {
      continue
    }
    if (part === '..') {
      if (stack.length > 0 && stack[stack.length - 1] !== '..') {
        stack.pop()
      } else {
        stack.push('..')
      }
    } else {
      stack.push(part)
    }
  }
  return stack.join('/')
}

/**
 * Path-boundary-safe suffix match.
 * Prevents 'native_tool_call/Foo.tsx' from matching cleanPath 'tool_call/Foo.tsx'
 * by requiring that the matched suffix starts at a '/' boundary in the key.
 */
function pathEndsWith(key: string, cleanPath: string): boolean {
  if (!key.endsWith(cleanPath)) return false
  const matchStart = key.length - cleanPath.length
  // must be at start of string or preceded by '/'
  return matchStart === 0 || key[matchStart - 1] === '/'
}

function findFuzzyKey(
  map: Record<string, unknown>,
  normalizedPath: string
): string | undefined {
  const cleanPath = normalizedPath.replace(/^\.+\//, '')
  return Object.keys(map).find(
    (key) => pathEndsWith(key, cleanPath) || pathEndsWith(cleanPath, key.replace(/^\.+\//, ''))
  )
}

export class RegistryComponentLoader {
  private componentCache: Map<string, TemplateComponent>
  private fallbackComponent: LazyComponent | null
  private deps: RegistryComponentLoaderDeps

  constructor(overrides: Partial<RegistryComponentLoaderDeps> = {}) {
    this.componentCache = new Map()
    this.fallbackComponent = null
    this.deps = buildLoaderDeps(overrides)
  }

  getFallback(): LazyComponent {
    if (!this.fallbackComponent) {
      this.fallbackComponent = this.deps.createLazy(
        () => this.deps.importFallback() as Promise<{ default: ComponentType<unknown> }>
      )
    }
    return this.fallbackComponent
  }

  loadComponent(path: string): TemplateComponent {
    const normalizedPath = normalizeRelativePath(path)
    if (this.componentCache.has(normalizedPath)) {
      return this.componentCache.get(normalizedPath)!
    }

    let eagerModule = this.deps.eagerComponents[normalizedPath]
    if (!eagerModule) {
      const matchedKey = findFuzzyKey(this.deps.eagerComponents, normalizedPath)
      if (matchedKey) {
        eagerModule = this.deps.eagerComponents[matchedKey]
      }
    }

    if (eagerModule) {
      const component = componentFromModule(eagerModule)
      this.componentCache.set(normalizedPath, component)
      return component
    }

    let importFn = this.deps.componentImports[normalizedPath]
    if (!importFn) {
      const matchedKey = findFuzzyKey(this.deps.componentImports, normalizedPath)
      if (matchedKey) {
        importFn = this.deps.componentImports[matchedKey]
      }
    }

    if (!importFn) {
      this.deps.warn(
        `[SegmentRegistry] Component not found: ${normalizedPath}. Available eager keys: [${Object.keys(this.deps.eagerComponents).join(', ')}], Available lazy keys: [${Object.keys(this.deps.componentImports).join(', ')}]`
      )
      return this.getFallback()
    }

    const lazyComponent = this.deps.createLazy(
      importFn as () => Promise<{ default: ComponentType<unknown> }>
    )
    this.componentCache.set(normalizedPath, lazyComponent)
    return lazyComponent
  }

  async preloadTypes(
    blockTypes: string[],
    manifestMap: Map<string, BlockManifest>
  ): Promise<void> {
    const preloadPromises: Promise<void>[] = []
    const orderedBlockTypes = [...blockTypes].sort(
      (left, right) =>
        Number(this.deps.criticalTypes.has(right)) - Number(this.deps.criticalTypes.has(left))
    )

    for (const blockType of orderedBlockTypes) {
      const manifest = manifestMap.get(blockType)
      if (!manifest?.templates) {
        continue
      }

      const folder = manifest._folder
      for (const [, config] of Object.entries(manifest.templates)) {
        if (!config.component) {
          continue
        }

        const componentFile = config.component.startsWith('./') ? config.component.slice(2) : config.component
        const componentPath = normalizeRelativePath(`../${folder}/${componentFile}`)
        if (this.componentCache.has(componentPath)) {
          continue
        }

        let eagerModule = this.deps.eagerComponents[componentPath]
        if (!eagerModule) {
          const matchedKey = findFuzzyKey(this.deps.eagerComponents, componentPath)
          if (matchedKey) {
            eagerModule = this.deps.eagerComponents[matchedKey]
          }
        }

        if (eagerModule) {
          this.componentCache.set(componentPath, componentFromModule(eagerModule))
          continue
        }

        let importFn = this.deps.componentImports[componentPath]
        if (!importFn) {
          const matchedKey = findFuzzyKey(this.deps.componentImports, componentPath)
          if (matchedKey) {
            importFn = this.deps.componentImports[matchedKey]
          }
        }

        if (!importFn) {
          continue
        }

        preloadPromises.push(
          importFn()
            .then((module: ModuleWithDefault) => {
              this.componentCache.set(componentPath, componentFromModule(module))
            })
            .catch((err) => {
              this.deps.warn(`[SegmentRegistry] Failed to preload ${componentPath}:`, err)
            })
        )
      }
    }

    await Promise.all(preloadPromises)
  }

  clearCache(): void {
    this.componentCache.clear()
  }
}
