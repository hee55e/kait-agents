import '@codingame/monaco-vscode-theme-defaults-default-extension'
import '@codingame/monaco-vscode-javascript-default-extension'
import '@codingame/monaco-vscode-typescript-language-features-default-extension'

import { initialize } from '@codingame/monaco-vscode-api'
import { Emitter, Event } from '@codingame/monaco-vscode-api/vscode/vs/base/common/event'
import {
  FileChangeType,
  FileSystemProviderCapabilities,
  FileSystemProviderError,
  FileSystemProviderErrorCode,
  FileType,
  registerFileSystemOverlay,
  type IFileChange,
  type IFileDeleteOptions,
  type IFileOverwriteOptions,
  type IFileSystemProviderWithFileReadWriteCapability,
  type IFileWriteOptions,
  type IStat,
  type IWatchOptions,
} from '@codingame/monaco-vscode-files-service-override'
import getFilesServiceOverride from '@codingame/monaco-vscode-files-service-override'
import { URI } from '@codingame/monaco-vscode-api/vscode/vs/base/common/uri'
import getConfigurationServiceOverride, {
  initUserConfiguration,
} from '@codingame/monaco-vscode-configuration-service-override'
import getExtensionsServiceOverride from '@codingame/monaco-vscode-extensions-service-override'
import getLanguagesServiceOverride from '@codingame/monaco-vscode-languages-service-override'
import getTextmateServiceOverride from '@codingame/monaco-vscode-textmate-service-override'
import getThemeServiceOverride from '@codingame/monaco-vscode-theme-service-override'
import editorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker'
import extensionHostWorker from '@codingame/monaco-vscode-api/workers/extensionHost.worker?worker'
import textmateWorker from '@codingame/monaco-vscode-textmate-service-override/worker?worker'

import apiClient from '../api/client'

const CACHE_TTL_MS = 1500
const MONACO_VSCODE_SETTINGS = JSON.stringify(
  {
    'editor.semanticHighlighting.enabled': true,
    'js/ts.tsserver.web.projectWideIntellisense.enabled': true,
    'js/ts.tsserver.web.typeAcquisition.enabled': false,
    'typescript.disableAutomaticTypeAcquisition': true,
  },
  null,
  2
)

type CacheEntry<T> = {
  value: T
  updatedAt: number
}

declare global {
  interface Window {
    MonacoEnvironment?: {
      getWorker?: (moduleId: string, label: string) => Worker
    }
  }
}

function shouldEnableWorkerExtensionHost(): boolean {
  return false
}

function now(): number {
  return Date.now()
}

function isFresh<T>(entry: CacheEntry<T> | undefined): entry is CacheEntry<T> {
  return !!entry && now() - entry.updatedAt < CACHE_TTL_MS
}

function toFsPath(resource: URI): string {
  return resource.fsPath
}

function dirname(filePath: string): string | null {
  const normalized = filePath.replace(/\\/g, '/')
  const index = normalized.lastIndexOf('/')
  if (index <= 0) {
    return normalized.startsWith('/') ? '/' : null
  }
  return normalized.slice(0, index)
}

function basename(filePath: string): string {
  const normalized = filePath.replace(/\\/g, '/')
  const index = normalized.lastIndexOf('/')
  return index >= 0 ? normalized.slice(index + 1) : normalized
}

function statFromDirectoryEntry(entry: {
  is_dir: boolean
  modified?: string
  size?: number
}): IStat {
  const parsedModified = entry.modified ? Date.parse(entry.modified) : NaN
  const timestamp = Number.isFinite(parsedModified) ? parsedModified : now()

  return {
    type: entry.is_dir ? FileType.Directory : FileType.File,
    ctime: timestamp,
    mtime: timestamp,
    size: entry.size ?? 0,
  }
}

function fileSystemError(code: FileSystemProviderErrorCode, message: string): FileSystemProviderError {
  return FileSystemProviderError.create(message, code)
}

class KaitApiFileSystemProvider implements IFileSystemProviderWithFileReadWriteCapability {
  readonly capabilities =
    FileSystemProviderCapabilities.FileReadWrite |
    FileSystemProviderCapabilities.PathCaseSensitive

  readonly onDidChangeCapabilities = Event.None

  private readonly onDidChangeFileEmitter = new Emitter<readonly IFileChange[]>()
  readonly onDidChangeFile = this.onDidChangeFileEmitter.event

  private readonly fileCache = new Map<string, CacheEntry<Uint8Array>>()
  private readonly directoryCache = new Map<string, CacheEntry<[string, FileType][]>>()
  private readonly statCache = new Map<string, CacheEntry<IStat>>()
  private readonly fileInflight = new Map<string, Promise<Uint8Array>>()
  private readonly directoryInflight = new Map<string, Promise<[string, FileType][]>>()
  private readonly encoder = new TextEncoder()
  private readonly decoder = new TextDecoder()

  watch(_resource: URI, _opts: IWatchOptions) {
    return { dispose() {} }
  }

  async stat(resource: URI): Promise<IStat> {
    const filePath = toFsPath(resource)
    const cached = this.statCache.get(filePath)
    if (isFresh(cached)) return cached.value

    const parentPath = dirname(filePath)
    if (parentPath) {
      try {
        const listing = await this.readdir(URI.file(parentPath))
        const childName = basename(filePath)
        const childType = listing.find(([name]) => name === childName)?.[1]
        if (childType != null) {
          const inferredStat: IStat = {
            type: childType,
            ctime: now(),
            mtime: now(),
            size: 0,
          }
          this.setStat(filePath, inferredStat)
          return inferredStat
        }
      } catch {
        // Fall back to validatePath below when parent listing is unavailable.
      }
    }

    const validation = await apiClient.validatePath(filePath).catch(() => null)
    if (!validation?.valid) {
      throw fileSystemError(FileSystemProviderErrorCode.FileNotFound, `Path not found: ${filePath}`)
    }

    if (validation.is_dir) {
      const directoryStat: IStat = {
        type: FileType.Directory,
        ctime: now(),
        mtime: now(),
        size: 0,
      }
      this.setStat(filePath, directoryStat)
      return directoryStat
    }

    const bytes = await this.readFile(resource)
    const fileStat: IStat = {
      type: FileType.File,
      ctime: now(),
      mtime: now(),
      size: bytes.byteLength,
    }
    this.setStat(filePath, fileStat)
    return fileStat
  }

  async readdir(resource: URI): Promise<[string, FileType][]> {
    const directoryPath = toFsPath(resource)
    const cached = this.directoryCache.get(directoryPath)
    if (isFresh(cached)) return cached.value

    const inflight = this.directoryInflight.get(directoryPath)
    if (inflight) return inflight

    const request = apiClient
      .listDirectory(directoryPath, {
        include_mtime: true,
        include_size: true,
      })
      .then((listing) => {
        const entries = [...listing.directories, ...listing.files]
        const result = entries.map((entry) => [entry.name, entry.is_dir ? FileType.Directory : FileType.File] as [string, FileType])
        this.directoryCache.set(directoryPath, { value: result, updatedAt: now() })

        for (const entry of entries) {
          const childPath = entry.path
          this.setStat(childPath, statFromDirectoryEntry(entry))
        }

        return result
      })
      .catch((error: unknown) => {
        const message =
          (error as { response?: { data?: { detail?: string } }; message?: string }).response?.data?.detail ||
          (error as { message?: string }).message ||
          `Failed to list directory: ${directoryPath}`

        throw fileSystemError(FileSystemProviderErrorCode.FileNotFound, message)
      })
      .finally(() => {
        this.directoryInflight.delete(directoryPath)
      })

    this.directoryInflight.set(directoryPath, request)
    return request
  }

  async readFile(resource: URI): Promise<Uint8Array> {
    const filePath = toFsPath(resource)
    const cached = this.fileCache.get(filePath)
    if (isFresh(cached)) return cached.value.slice()

    const inflight = this.fileInflight.get(filePath)
    if (inflight) return (await inflight).slice()

    const request = apiClient
      .readFileContent(filePath)
      .then((response) => {
        const bytes = this.encoder.encode(response.content ?? '')
        const timestamp = now()

        this.fileCache.set(filePath, { value: bytes, updatedAt: timestamp })
        this.setStat(filePath, {
          type: FileType.File,
          ctime: timestamp,
          mtime: timestamp,
          size: response.size ?? bytes.byteLength,
        })

        return bytes
      })
      .catch((error: unknown) => {
        const message =
          (error as { response?: { data?: { detail?: string } }; message?: string }).response?.data?.detail ||
          (error as { message?: string }).message ||
          `Failed to read file: ${filePath}`

        throw fileSystemError(FileSystemProviderErrorCode.FileNotFound, message)
      })
      .finally(() => {
        this.fileInflight.delete(filePath)
      })

    this.fileInflight.set(filePath, request)
    return (await request).slice()
  }

  async writeFile(resource: URI, content: Uint8Array, _opts: IFileWriteOptions): Promise<void> {
    const filePath = toFsPath(resource)
    await apiClient.writeFileContent(filePath, this.decoder.decode(content))

    const timestamp = now()
    const nextBytes = content.slice()
    this.fileCache.set(filePath, { value: nextBytes, updatedAt: timestamp })
    this.setStat(filePath, {
      type: FileType.File,
      ctime: timestamp,
      mtime: timestamp,
      size: nextBytes.byteLength,
    })
    this.invalidateDirectory(dirname(filePath))
    this.emit([{ resource, type: FileChangeType.UPDATED }])
  }

  async mkdir(resource: URI): Promise<void> {
    const directoryPath = toFsPath(resource)
    const parentPath = dirname(directoryPath)
    const name = basename(directoryPath)
    if (!parentPath || !name) {
      throw fileSystemError(FileSystemProviderErrorCode.NoPermissions, `Cannot create directory: ${directoryPath}`)
    }

    await apiClient.createFolder(parentPath, name)

    const timestamp = now()
    this.setStat(directoryPath, {
      type: FileType.Directory,
      ctime: timestamp,
      mtime: timestamp,
      size: 0,
    })
    this.invalidateDirectory(parentPath)
    this.emit([{ resource, type: FileChangeType.ADDED }])
  }

  async delete(resource: URI, _opts: IFileDeleteOptions): Promise<void> {
    const filePath = toFsPath(resource)
    await apiClient.deleteItem(filePath)

    this.clearPath(filePath)
    this.invalidateDirectory(dirname(filePath))
    this.emit([{ resource, type: FileChangeType.DELETED }])
  }

  async rename(from: URI, to: URI, _opts: IFileOverwriteOptions): Promise<void> {
    const fromPath = toFsPath(from)
    const toPath = toFsPath(to)
    const fromParent = dirname(fromPath)
    const toParent = dirname(toPath)
    const nextName = basename(toPath)

    if (!toParent || !nextName) {
      throw fileSystemError(FileSystemProviderErrorCode.NoPermissions, `Cannot rename to: ${toPath}`)
    }

    if (fromParent === toParent) {
      await apiClient.renameItem(fromPath, nextName)
    } else {
      const moveResult = await apiClient.copyOrMoveItem(fromPath, toParent, true)
      if (basename(moveResult.new_path) !== nextName) {
        await apiClient.renameItem(moveResult.new_path, nextName)
      }
    }

    this.clearPath(fromPath)
    this.clearPath(toPath)
    this.invalidateDirectory(fromParent)
    this.invalidateDirectory(toParent)
    this.emit([
      { resource: from, type: FileChangeType.DELETED },
      { resource: to, type: FileChangeType.ADDED },
    ])
  }

  private emit(changes: IFileChange[]): void {
    this.onDidChangeFileEmitter.fire(changes)
  }

  private setStat(filePath: string, stat: IStat): void {
    this.statCache.set(filePath, { value: stat, updatedAt: now() })
  }

  private invalidateDirectory(directoryPath: string | null): void {
    if (!directoryPath) return
    this.directoryCache.delete(directoryPath)
    this.statCache.delete(directoryPath)
  }

  private clearPath(filePath: string): void {
    this.fileCache.delete(filePath)
    this.statCache.delete(filePath)
    this.directoryCache.delete(filePath)
  }
}

function ensureWorkbenchContainer(): HTMLElement {
  const existing = document.getElementById('kait-monaco-vscode-workbench')
  if (existing) return existing

  const container = document.createElement('div')
  container.id = 'kait-monaco-vscode-workbench'
  container.setAttribute('aria-hidden', 'true')
  container.style.position = 'fixed'
  container.style.width = '0'
  container.style.height = '0'
  container.style.overflow = 'hidden'
  container.style.opacity = '0'
  container.style.pointerEvents = 'none'
  document.body.appendChild(container)
  return container
}

function installMonacoEnvironment(): void {
  window.MonacoEnvironment = {
    ...window.MonacoEnvironment,
    getWorker(_moduleId: string, label: string) {
      if (label === 'extensionHostWorkerMain' && shouldEnableWorkerExtensionHost()) {
        return new extensionHostWorker()
      }
      if (label === 'TextMateWorker') {
        return new textmateWorker()
      }
      return new editorWorker()
    },
  }
}

let monacoVscodeInitializationPromise: Promise<void> | null = null
let fileSystemOverlayRegistered = false

export function initializeMonacoVscode(): Promise<void> {
  if (monacoVscodeInitializationPromise) return monacoVscodeInitializationPromise

  monacoVscodeInitializationPromise = (async () => {
    const enableWorkerExtensionHost = shouldEnableWorkerExtensionHost()

    installMonacoEnvironment()
    await initUserConfiguration(MONACO_VSCODE_SETTINGS)
    await initialize(
      {
        ...getConfigurationServiceOverride(),
        ...getFilesServiceOverride(),
        ...getThemeServiceOverride(),
        ...getLanguagesServiceOverride(),
        ...getTextmateServiceOverride(),
        ...getExtensionsServiceOverride({ enableWorkerExtensionHost }),
      },
      ensureWorkbenchContainer(),
      {
        enableWorkspaceTrust: false,
        workspaceProvider: {
          workspace: undefined,
          trusted: true,
          open: async () => false,
        },
      }
    )

    if (!fileSystemOverlayRegistered) {
      registerFileSystemOverlay(1, new KaitApiFileSystemProvider())
      fileSystemOverlayRegistered = true
    }
  })().catch((error) => {
    monacoVscodeInitializationPromise = null
    throw error
  })

  return monacoVscodeInitializationPromise
}
