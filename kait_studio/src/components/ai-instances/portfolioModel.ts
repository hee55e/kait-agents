// Editor draft helpers. Canonical transport mapping belongs to portfolioApi.ts.
export interface PortfolioArtifact { label: string; url?: string; kind: 'link' | 'asset' | 'text'; text?: string; asset_id?: string }
export interface PortfolioNotes { strengths: string; limitations: string; criteria: string; provenance: string; tools_and_help: string; test_refs: string[] }
export const emptyNotes = (): PortfolioNotes => ({ strengths: '', limitations: '', criteria: '', provenance: '', tools_and_help: '', test_refs: [] })
export interface PortfolioCredit { ai_instance_id: string; role: string }
export interface PortfolioWork {
  id: string
  title: string
  summary: string
  category: string
  visibility: 'private' | 'published'
  cover_url: string | null
  cover_asset_id: string | null
  artifacts: PortfolioArtifact[]
  example_prompt?: string
  credits: PortfolioCredit[]
  internal_notes: PortfolioNotes
  revision: number
  order: number
  archived: boolean
}
export interface PortfolioCollection {
  version: number
  enabled: boolean
  featured_work_id: string | null
  works: PortfolioWork[]
}
// Deliberately not derived by Omit: no private field can leak through spreading.
export interface PublicPortfolioWork {
  id: string; title: string; summary: string; category: string; cover_url: string | null
  artifacts: PortfolioArtifact[]; example_prompt?: string; credits: PortfolioCredit[]
}
export interface PublicPortfolio { enabled: boolean; featured_work_id: string | null; works: PublicPortfolioWork[] }
export const emptyPortfolio = (): PortfolioCollection => ({ version: 0, enabled: false, featured_work_id: null, works: [] })
export function createPortfolioWork(order: number): PortfolioWork {
  return { id: crypto.randomUUID(), title: '', summary: '', category: '', visibility: 'private', cover_url: null, cover_asset_id: null, artifacts: [], credits: [], internal_notes: emptyNotes(), revision: 0, order, archived: false }
}
export function safePortfolioUrl(value: string, allowAsset = true): boolean {
  if (!value || Array.from(value).some(char => char.charCodeAt(0) <= 32 || char.charCodeAt(0) === 127 || char === '\\')) return false
  if (allowAsset && /^\/api\/v1\/(?:ai\/instances|public\/ai)\/[\w-]+\/portfolio\/assets\/[\w-]+$/.test(value)) return true
  try {
    const url = new URL(value)
    const host = url.hostname.toLowerCase().replace(/\.$/, '')
    if (url.protocol !== 'https:' || url.username || url.password || (url.port && url.port !== '443')) return false
    const forbidden = new Set(['token','accesstoken','refreshtoken','apikey','authorization','auth','signature','sig','credential','password','secret','keypairid','policy','googleaccessid','awsaccesskeyid','jwt','bearer'])
    for (const params of [url.searchParams, new URLSearchParams(url.hash.slice(1)), new URLSearchParams(url.hash.slice(1).split('?').slice(1).join('?'))]) {
      for (const key of params.keys()) {
        const normalized = decodeURIComponent(key).toLowerCase().replace(/[-_]/g, '')
        if (forbidden.has(normalized) || normalized.startsWith('xamz') || normalized.startsWith('xgoog')) return false
      }
    }
    const path = decodeURIComponent(url.pathname).toLowerCase()
    if (path.includes('/assets/access/') || path.includes('/assets/public/')) return false
    if (!host.includes('.') || host === 'localhost' || host === 'metadata.google.internal' || /\.(localhost|local|internal|invalid)$/.test(host)) return false
    if (/^(127\.|10\.|192\.168\.|169\.254\.|0\.)/.test(host) || /^172\.(1[6-9]|2[0-9]|3[01])\./.test(host)) return false
    return true
  } catch { return false }
}
export function previewPortfolioDraft(collection: PortfolioCollection): PublicPortfolio {
  return {
    enabled: collection.enabled,
    featured_work_id: collection.featured_work_id,
    works: collection.enabled ? collection.works.filter(w => !w.archived && w.visibility === 'published').map(w => ({
      id: w.id, title: w.title, summary: w.summary, category: w.category,
      cover_url: w.cover_url && safePortfolioUrl(w.cover_url) ? w.cover_url : null,
      artifacts: w.artifacts.map(a => ({ label: a.label, url: a.url && safePortfolioUrl(a.url) ? a.url : undefined, kind: a.kind, text: a.text, asset_id: a.asset_id })),
      example_prompt: w.example_prompt,
      credits: w.credits.map(c => ({ ai_instance_id: c.ai_instance_id, role: c.role })),
    })) : [],
  }
}
export function movePortfolioWork(collection: PortfolioCollection, id: string, delta: -1 | 1): PortfolioCollection {
  const active = collection.works.filter(w => !w.archived)
  const from = active.findIndex(work => work.id === id)
  const to = from + delta
  if (from < 0 || to < 0 || to >= active.length) return collection
  ;[active[from], active[to]] = [active[to], active[from]]
  return { ...collection, works: [...active.map((work, order) => ({ ...work, order })), ...collection.works.filter(w => w.archived)] }
}
export function normalizePortfolioFeature(collection: PortfolioCollection): PortfolioCollection {
  const valid = collection.works.some(w => w.id === collection.featured_work_id && !w.archived && w.visibility === 'published')
  return valid ? collection : { ...collection, featured_work_id: null }
}
export type PortfolioIssue = 'titleRequired' | 'unsafeUrl' | 'featureRequired' | 'tooLong'
export function validatePortfolio(collection: PortfolioCollection): PortfolioIssue | null {
  if (collection.featured_work_id && !collection.works.some(w => !w.archived && w.visibility === 'published' && w.id === collection.featured_work_id)) return 'featureRequired'
  for (const w of collection.works) {
    if (w.archived) continue
    if (!w.title.trim()) return 'titleRequired'
    if (w.title.length > 160 || w.summary.length > 2000 || w.category.length > 80 || Object.entries(w.internal_notes).some(([key, value]) => typeof value === 'string' && value.length > (key === 'criteria' ? 8000 : 4000)) || (w.example_prompt?.length || 0) > 4000) return 'tooLong'
    if ((w.cover_url && !safePortfolioUrl(w.cover_url)) || w.artifacts.some(a => a.kind === 'link' && (!a.url || !safePortfolioUrl(a.url, false)))) return 'unsafeUrl'
  }
  return null
}

export function previewPortfolioOwnerDraft(collection: PortfolioCollection): PublicPortfolio {
  return previewPortfolioDraft({ ...collection, enabled: true, works: collection.works.filter(w => !w.archived).map(w => ({ ...w, visibility: 'published' })) })
}
