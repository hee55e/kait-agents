import type { BlockManifest } from './types'

export type ManifestModule = { default?: BlockManifest } | BlockManifest

function extractFolderFromManifestPath(path: string): string | null {
  const match = path.match(/^\.{1,2}\/([^/]+)\/manifest\.json$/)
  return match?.[1] || null
}

function unwrapManifest(module: ManifestModule): BlockManifest {
  return (module as { default?: BlockManifest }).default || (module as BlockManifest)
}

export function buildManifestMap(
  manifestModules: Record<string, ManifestModule>,
  onWarn?: (message: string) => void
): Map<string, BlockManifest> {
  const manifestMap = new Map<string, BlockManifest>()

  for (const [path, module] of Object.entries(manifestModules)) {
    const folderName = extractFolderFromManifestPath(path)
    if (!folderName) {
      onWarn?.(`[SegmentRegistry] Invalid manifest path: ${path}`)
      continue
    }

    const manifest = unwrapManifest(module)
    const type = manifest.type || folderName
    manifestMap.set(type, {
      ...manifest,
      _path: path,
      _folder: folderName,
    })
  }

  return manifestMap
}
