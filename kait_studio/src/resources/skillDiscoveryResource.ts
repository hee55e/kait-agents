import type {
  AvailableSkill,
  AvailableSkillListResponse,
  AvailableSkillPackage,
  AvailableSkillPackageFile,
  SkillExecutionMode,
  SkillSourceKind,
  UserSkill,
} from '../api/client'
import { apiClient } from '../api/client'

export interface SkillCreatorCatalogValue {
  id: string | null
  displayName: string
  kind: string
  key: string
}

export interface SkillProvenanceCatalogValue {
  source: string | null
  sourceUrl: string | null
  sourceRevision: string | null
}

export interface AvailableSkillWorkDomainCatalogFacet {
  id: string
  label: string
  labelEn: string
  description: string
  descriptionEn: string
  count: number
}

export interface AvailableSkillCatalogItem {
  name: string
  displayName: string
  description: string
  sourceKind: SkillSourceKind
  /** Account-scoped presentation icon; never part of the runtime manifest. */
  iconUrl?: string | null
  mode?: SkillExecutionMode
  argumentHint?: string
  arguments?: string[]
  version?: string | null
  category?: string
  tags?: string[]
  workDomains?: string[]
  creator?: SkillCreatorCatalogValue | null
  provenance?: SkillProvenanceCatalogValue | null
  creationOrigin?: string
  authorshipVerified?: boolean
  body?: string | null
  raw?: AvailableSkill | UserSkill | Record<string, unknown>
}

export interface AvailableSkillCatalogLimitation {
  code: 'db-user-skills-only'
  message: string
}

export interface AvailableSkillCatalogGroup {
  category: string
  skills: AvailableSkillCatalogItem[]
  total: number
}

export interface AvailableSkillCatalogResource {
  skills: AvailableSkillCatalogItem[]
  groups: AvailableSkillCatalogGroup[]
  categories: Record<string, number>
  workDomains: AvailableSkillWorkDomainCatalogFacet[] | null
  limitations: AvailableSkillCatalogLimitation[]
  stale?: boolean
  revalidating?: boolean
}

function readString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function readStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string' && item.trim().length > 0).map((item) => item.trim())
}

function normalizeSkillCategory(value: unknown): string {
  const text = readString(value)?.toLowerCase().replace(/[\\/\s]+/g, '.').replace(/\.+/g, '.').replace(/^\.|\.$/g, '')
  return text || 'uncategorized'
}

function stableCreatorKey(value: string): string {
  let hash = 0x811c9dc5
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index)
    hash = Math.imul(hash, 0x01000193)
  }
  return `creator-${(hash >>> 0).toString(36)}`
}

function normalizeCreator(skill: UserSkill | AvailableSkill): SkillCreatorCatalogValue | null {
  const authorship = skill.authorship
  const creator = authorship?.creator
  const displayName = readString(creator?.display_name)
  const kind = readString(creator?.kind)
  if (!displayName || !kind) return null
  const id = readString(creator?.id) || null
  return {
    id,
    displayName,
    kind,
    key: stableCreatorKey(id ? `${kind}:${id}` : `${kind}:name:${displayName.toLocaleLowerCase()}`),
  }
}


function normalizeProvenance(skill: UserSkill | AvailableSkill): SkillProvenanceCatalogValue | null {
  const provenance = skill.authorship?.provenance
  if (!provenance) return null
  const source = readString(provenance.source) || null
  const sourceUrl = readString(provenance.source_url) || null
  const sourceRevision = readString(provenance.source_revision) || null
  if (!source && !sourceUrl) return null
  return { source, sourceUrl, sourceRevision }
}

function readSkillFrontmatter(skill: UserSkill | AvailableSkill): Record<string, unknown> {
  return skill.frontmatter && typeof skill.frontmatter === 'object' && !Array.isArray(skill.frontmatter)
    ? skill.frontmatter as Record<string, unknown>
    : {}
}

export function normalizeUserSkillForCatalog(skill: UserSkill | AvailableSkill): AvailableSkillCatalogItem {
  const frontmatter = readSkillFrontmatter(skill)
  const displayName = readString(skill.display_name) || readString(frontmatter.name) || skill.name
  const description =
    readString(skill.description) ||
    readString(frontmatter.description) ||
    readString(skill.when_to_use) ||
    readString(frontmatter.when_to_use) ||
    'No description provided.'
  const mode = (readString((skill as AvailableSkill).mode) || readString(frontmatter.context)) as SkillExecutionMode | undefined
  const argumentHint = readString((skill as AvailableSkill).argument_hint) || readString(frontmatter.argument_hint) || readString(frontmatter['argument-hint'])
  const argumentsList = readStringArray((skill as AvailableSkill).arguments).length > 0
    ? readStringArray((skill as AvailableSkill).arguments)
    : readStringArray(frontmatter.arguments)

  const creator = normalizeCreator(skill)
  const provenance = normalizeProvenance(skill)
  const creationOrigin = readString(skill.authorship?.creation_origin) || 'legacy_unknown'
  const authorshipVerified = skill.authorship?.verified === true

  return {
    name: skill.name,
    displayName,
    description,
    sourceKind: skill.source_kind || 'user',
    iconUrl: readString((skill as AvailableSkill).icon_url) || null,
    mode,
    argumentHint,
    arguments: argumentsList,
    version: skill.version || readString(frontmatter.version) || null,
    category: normalizeSkillCategory(skill.category || frontmatter.category),
    tags: readStringArray(Array.isArray(skill.tags) ? skill.tags : frontmatter.tags).map((tag) => tag.toLowerCase()),
    workDomains: readStringArray((skill as AvailableSkill).work_domains),
    creator,
    provenance,
    creationOrigin,
    authorshipVerified,
    body: typeof (skill as AvailableSkill).body === 'string' ? (skill as AvailableSkill).body : null,
    raw: skill,
  }
}

export function groupAvailableSkillsByCategory(skills: AvailableSkillCatalogItem[]): AvailableSkillCatalogGroup[] {
  const grouped = new Map<string, AvailableSkillCatalogItem[]>()
  for (const skill of skills) {
    const category = normalizeSkillCategory(skill.category)
    if (!grouped.has(category)) grouped.set(category, [])
    grouped.get(category)!.push(skill)
  }
  return Array.from(grouped.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([category, items]) => ({ category, skills: items, total: items.length }))
}

function normalizeWorkDomainFacets(value: AvailableSkillListResponse['work_domains']): AvailableSkillWorkDomainCatalogFacet[] | null {
  if (!Array.isArray(value)) return null
  return value.flatMap((facet) => {
    const id = readString(facet?.id)
    const label = readString(facet?.label)
    const labelEn = readString(facet?.label_en)
    const description = readString(facet?.description)
    const descriptionEn = readString(facet?.description_en)
    const count = typeof facet?.count === 'number' && Number.isFinite(facet.count) && facet.count >= 0
      ? facet.count
      : 0
    if (!id || !label || !labelEn || !description || !descriptionEn) return []
    return [{ id, label, labelEn, description, descriptionEn, count }]
  })
}

export function normalizeAvailableSkillCatalog(
  response: AvailableSkillListResponse | Array<UserSkill | AvailableSkill>,
): AvailableSkillCatalogResource {
  const skills = Array.isArray(response) ? response : response.skills
  const workDomains = Array.isArray(response) ? null : normalizeWorkDomainFacets(response.work_domains)
  const seen = new Set<string>()
  const catalogSkills: AvailableSkillCatalogItem[] = []
  for (const skill of skills) {
    if (!skill?.name || seen.has(skill.name)) continue
    seen.add(skill.name)
    catalogSkills.push(normalizeUserSkillForCatalog(skill))
  }

  catalogSkills.sort((a, b) => {
    const sourceCompare = String(a.sourceKind).localeCompare(String(b.sourceKind))
    if (sourceCompare !== 0) return sourceCompare
    return a.displayName.localeCompare(b.displayName)
  })

  const groups = groupAvailableSkillsByCategory(catalogSkills)
  const categories = Object.fromEntries(groups.map((group) => [group.category, group.total]))

  return {
    skills: catalogSkills,
    groups,
    categories,
    workDomains,
    limitations: [],
    stale: false,
    revalidating: false,
  }
}

const CATALOG_TTL_MS = 30_000
const DETAIL_TTL_MS = 5 * 60_000
const MAX_CATALOG_SCOPES = 16
const MAX_DETAIL_ENTRIES = 128
interface CatalogEntry {
  value: AvailableSkillCatalogResource | null
  promise: Promise<AvailableSkillCatalogResource> | null
  expiresAt: number
}

const catalogCache = new Map<string, CatalogEntry>()

function nowMs(): number {
  return typeof performance !== 'undefined' && typeof performance.now === 'function' ? performance.now() : Date.now()
}

function normalizeProjectRoot(projectRoot?: string | null): string | null {
  const normalized = typeof projectRoot === 'string' ? projectRoot.trim() : ''
  return normalized || null
}

function normalizeProcessorId(processorId?: string | null): string | null {
  const normalized = typeof processorId === 'string' ? processorId.trim() : ''
  return normalized || null
}

function resolveAvailableSkillScope(projectRoot?: string | null, processorId?: string | null) {
  const normalizedProcessorId = normalizeProcessorId(processorId)
  return {
    processorId: normalizedProcessorId,
    // This is a compatibility hint, never server authority. The backend
    // ignores it on server and verifies the persisted processor selector.
    projectRoot: normalizeProjectRoot(projectRoot),
  }
}

function availableSkillScopeKey(projectRoot: string | null, processorId: string | null): string {
  return JSON.stringify([processorId, projectRoot])
}

async function fetchCatalog(
  ttlMs = CATALOG_TTL_MS,
  projectRoot: string | null = null,
  processorId: string | null = null,
): Promise<AvailableSkillCatalogResource> {
  const key = availableSkillScopeKey(projectRoot, processorId)
  const entry = catalogCache.get(key) || { value: null, promise: null, expiresAt: 0 }
  if (entry.promise) return entry.promise

  const promise = apiClient.listAvailableSkills(projectRoot, { processorId })
    .then((response) => {
      const value = normalizeAvailableSkillCatalog(response)
      entry.value = value
      entry.expiresAt = nowMs() + ttlMs
      return value
    })
    .finally(() => {
      if (entry.promise === promise) entry.promise = null
      // Keep pending requests deduplicated; bound retained completed scopes.
      for (const [cachedKey, cachedEntry] of catalogCache) {
        if (catalogCache.size <= MAX_CATALOG_SCOPES) break
        if (cachedKey !== key && !cachedEntry.promise) catalogCache.delete(cachedKey)
      }
    })
  entry.promise = promise
  catalogCache.set(key, entry)
  return promise
}

export function loadAvailableSkillsCached(options?: { force?: boolean; ttlMs?: number; projectRoot?: string | null; processorId?: string | null }): Promise<AvailableSkillCatalogResource> {
  const ttlMs = options?.ttlMs ?? CATALOG_TTL_MS
  const { projectRoot, processorId } = resolveAvailableSkillScope(options?.projectRoot, options?.processorId)
  const key = availableSkillScopeKey(projectRoot, processorId)
  const entry = catalogCache.get(key)
  if (entry) {
    catalogCache.delete(key)
    catalogCache.set(key, entry)
  }
  const fresh = entry?.value !== null && entry?.value !== undefined && entry.expiresAt > nowMs()
  if (!options?.force && fresh) return Promise.resolve(entry.value!)
  if (!options?.force && entry?.value) {
    void fetchCatalog(ttlMs, projectRoot, processorId).catch((error) => {
      console.warn('[SkillCatalog] background revalidation failed', error)
    })
    return Promise.resolve({ ...entry.value, stale: true, revalidating: true })
  }
  return fetchCatalog(ttlMs, projectRoot, processorId)
}

export function prefetchAvailableSkillsCached(options?: { force?: boolean; ttlMs?: number; projectRoot?: string | null; processorId?: string | null }): void {
  void loadAvailableSkillsCached(options).catch((error) => {
    console.warn('[SkillCatalog] prefetch failed', error)
  })
}

export function invalidateAvailableSkillsCache(): void {
  for (const entry of catalogCache.values()) entry.expiresAt = 0
}

type DetailEntry = { value: AvailableSkill; expiresAt: number }
const detailCache = new Map<string, DetailEntry>()
const detailPromises = new Map<string, Promise<AvailableSkill>>()

function detailKey(skillName: string, projectRoot: string | null, processorId: string | null): string {
  return JSON.stringify([processorId, projectRoot, skillName])
}

export function loadAvailableSkillDetailCached(
  skillName: string,
  projectRoot: string | null,
  options: { force?: boolean; signal?: AbortSignal; ttlMs?: number; processorId?: string | null } = {},
): Promise<AvailableSkill> {
  const scope = resolveAvailableSkillScope(projectRoot, options.processorId)
  const key = detailKey(skillName, scope.projectRoot, scope.processorId)
  const cached = detailCache.get(key)
  if (!options.force && cached && cached.expiresAt > nowMs()) {
    detailCache.delete(key)
    detailCache.set(key, cached)
    return Promise.resolve(cached.value)
  }
  if (!options.force && detailPromises.has(key)) return detailPromises.get(key)!

  const promise = apiClient.getAvailableSkill(skillName, scope.projectRoot, {
    signal: options.signal,
    processorId: scope.processorId,
  })
    .then((value) => {
      if (detailPromises.get(key) === promise) {
        detailCache.delete(key)
        detailCache.set(key, { value, expiresAt: nowMs() + (options.ttlMs ?? DETAIL_TTL_MS) })
        while (detailCache.size > MAX_DETAIL_ENTRIES) detailCache.delete(detailCache.keys().next().value!)
      }
      return value
    })
    .finally(() => {
      if (detailPromises.get(key) === promise) detailPromises.delete(key)
    })
  detailPromises.set(key, promise)
  return promise
}

export function prefetchAvailableSkillDetail(
  skillName: string,
  projectRoot: string | null,
  options: { processorId?: string | null } = {},
): void {
  const run = () => void loadAvailableSkillDetailCached(skillName, projectRoot, options).catch((error) => {
    console.warn(`[SkillCatalog] detail prefetch failed: ${skillName}`, error)
  })
  if (typeof requestIdleCallback === 'function') requestIdleCallback(run, { timeout: 800 })
  else setTimeout(run, 80)
}


export function loadAvailableSkillPackage(
  skillName: string,
  projectRoot: string | null,
  options: { signal?: AbortSignal; processorId?: string | null } = {},
): Promise<AvailableSkillPackage> {
  const scope = resolveAvailableSkillScope(projectRoot, options.processorId)
  return apiClient.getAvailableSkillPackage(skillName, scope.projectRoot, {
    signal: options.signal,
    processorId: scope.processorId,
  })
}

export function loadAvailableSkillPackageFile(
  skillName: string,
  path: string,
  projectRoot: string | null,
  options: { signal?: AbortSignal; processorId?: string | null } = {},
): Promise<AvailableSkillPackageFile> {
  const scope = resolveAvailableSkillScope(projectRoot, options.processorId)
  return apiClient.getAvailableSkillPackageFile(skillName, path, scope.projectRoot, {
    signal: options.signal,
    processorId: scope.processorId,
  })
}
