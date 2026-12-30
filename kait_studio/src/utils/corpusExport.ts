import type { ExportArchiveEntry } from './exportArchive'
import {
  createTimestampSlug,
  sanitizeArchivePath,
  sanitizeArchiveSegment,
} from './exportArchive'

export interface CorpusExportImprint {
  imprint_id: string
  name?: string
  content?: string
  node_type?: string
  imprint_type?: string
  imprint_metadata?: {
    path?: string
    vfs_path?: string
    folder?: string
    [key: string]: unknown
  }
}

export interface CorpusExportEdge {
  source_id: string
  target_id: string
  relation_type: string
}

function normalizeCorpusPath(rawPath: unknown): string | null {
  if (typeof rawPath !== 'string') return null
  const trimmed = rawPath.trim().replace(/\\/g, '/')
  if (!trimmed) return null
  const normalized = trimmed.startsWith('/') ? trimmed : `/${trimmed}`
  return normalized.replace(/\/+/g, '/').replace(/\/$/, '') || '/'
}

function extractCorpusPath(imprint: CorpusExportImprint): string | null {
  const direct = normalizeCorpusPath(imprint.imprint_metadata?.path ?? imprint.imprint_metadata?.vfs_path)
  if (direct) return direct

  const folder = normalizeCorpusPath(imprint.imprint_metadata?.folder)
  const name = typeof imprint.name === 'string' ? imprint.name.trim() : ''
  if (folder && name) return normalizeCorpusPath(`${folder}/${name}`)
  return null
}

function getArchivePathForImprint(imprint: CorpusExportImprint): string {
  const metadataPath = extractCorpusPath(imprint)
  if (metadataPath) {
    const withoutLeadingSlash = metadataPath.replace(/^\/+/, '')
    const sanitized = sanitizeArchivePath(withoutLeadingSlash)
    if (imprint.node_type === 'folder') {
      return sanitized || sanitizeArchiveSegment(imprint.name || imprint.imprint_id || 'folder')
    }

    if (sanitized) {
      const lastSegment = sanitized.split('/').pop() || ''
      if (lastSegment.includes('.')) return sanitized
      return `${sanitized}.md`
    }
  }

  const fallback = sanitizeArchiveSegment(imprint.name || imprint.imprint_id || 'document')
  if (imprint.node_type === 'folder') return fallback
  return fallback.includes('.') ? fallback : `${fallback}.md`
}

function collectSelectedAndDescendants(
  selectedIds: string[],
  imprints: CorpusExportImprint[],
  edges: CorpusExportEdge[],
): CorpusExportImprint[] {
  const imprintById = new Map(imprints.map((imprint) => [imprint.imprint_id, imprint]))
  const childMap = new Map<string, string[]>()

  for (const edge of edges) {
    if (edge.relation_type !== 'part_of') continue
    const children = childMap.get(edge.target_id) || []
    children.push(edge.source_id)
    childMap.set(edge.target_id, children)
  }

  const visited = new Set<string>()
  const orderedIds: string[] = []

  const visit = (imprintId: string) => {
    if (visited.has(imprintId)) return
    visited.add(imprintId)
    orderedIds.push(imprintId)
    const children = childMap.get(imprintId) || []
    for (const childId of children) visit(childId)
  }

  for (const imprintId of selectedIds) visit(imprintId)

  return orderedIds
    .map((imprintId) => imprintById.get(imprintId) || null)
    .filter((imprint): imprint is CorpusExportImprint => imprint !== null)
}

export interface BuildCorpusExportArchiveInput {
  selectedIds: string[]
  imprints: CorpusExportImprint[]
  edges: CorpusExportEdge[]
  corpusName?: string
}

export interface BuildCorpusExportArchiveResult {
  fileName: string
  entries: ExportArchiveEntry[]
}

export function buildCorpusExportArchive({
  selectedIds,
  imprints,
  edges,
  corpusName,
}: BuildCorpusExportArchiveInput): BuildCorpusExportArchiveResult {
  const selectedImprints = collectSelectedAndDescendants(selectedIds, imprints, edges)
  const entries: ExportArchiveEntry[] = []

  for (const imprint of selectedImprints) {
    const archivePath = getArchivePathForImprint(imprint)
    if (imprint.node_type === 'folder') {
      entries.push({ path: archivePath, directory: true })
      continue
    }

    entries.push({
      path: archivePath,
      content: imprint.content ?? '',
    })
  }

  const safeCorpusName = sanitizeArchiveSegment(corpusName || 'corpus-export')
  const fileName = `${safeCorpusName}-${createTimestampSlug()}.zip`

  return { fileName, entries }
}
