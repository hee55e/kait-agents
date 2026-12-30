import apiClient from './client'
import { emptyNotes, type PortfolioCollection, type PortfolioWork, type PublicPortfolio, type PublicPortfolioWork } from '../components/ai-instances/portfolioModel'
import type { AxiosInstance } from 'axios'
export interface PortfolioAsset { asset_id: string; url: string; mime_type: string; filename: string; byte_size: number }
export interface PortfolioApi {
  load(id: string, signal?: AbortSignal): Promise<PortfolioCollection>
  save(id: string, draft: PortfolioCollection, humanConfirmed: boolean): Promise<PortfolioCollection>
  preview(id: string, signal?: AbortSignal): Promise<PublicPortfolio>
  upload(id: string, file: File): Promise<PortfolioAsset>
  assetBlob(url: string): Promise<Blob>
  deleteAsset(id: string, assetId: string): Promise<void>
}
export class PortfolioApiError extends Error { constructor(public status: number, public code: string) { super(code) } }
interface Page { version: number; enabled: boolean; featured_work_id: string | null; works: PortfolioWork[]; total: number; has_more: boolean; offset: number; limit: number }
const root = (id: string) => `/ai/instances/${encodeURIComponent(id)}/portfolio`
const publicRoot = (id: string) => `/public/ai/${encodeURIComponent(id)}/portfolio`
export function isPortfolioAssetPath(url: string): boolean { return /^\/api\/v1\/(?:ai\/instances|public\/ai)\/[\w-]+\/portfolio\/assets\/[\w-]+$/.test(url) }
function rethrow(error: unknown): never {
  if (error instanceof PortfolioApiError) throw error
  const response = (error as { response?: { status: number; data?: { detail?: { code?: string } } } }).response
  throw new PortfolioApiError(response?.status || 0, response?.data?.detail?.code || 'REQUEST_FAILED')
}
// v3 canonical /commit contract. Every private row, including archives, is loaded before Save.
export function createPortfolioApi(client: AxiosInstance): PortfolioApi {
  async function pages(path: string, params: Record<string, unknown>, signal?: AbortSignal): Promise<Page> {
    let first: Page | null = null
    const works: PortfolioWork[] = []
    for (let offset = 0; offset <= 200; offset += 100) {
      const page = (await client.get<Page>(path, { params: { ...params, limit: 100, offset }, signal })).data
      if (!first) first = page
      if (page.version !== first.version) throw new PortfolioApiError(409, 'VERSION_CONFLICT')
      works.push(...page.works)
      if (!page.has_more) {
        if (works.length !== page.total || new Set(works.map(w => w.id)).size !== works.length) throw new PortfolioApiError(409, 'INCOMPLETE_COLLECTION')
        return { ...first, works, has_more: false }
      }
    }
    throw new PortfolioApiError(422, 'COLLECTION_LIMIT')
  }
  async function load(id: string, signal?: AbortSignal): Promise<PortfolioCollection> {
    try {
      const collection = await pages(root(id), { include_archived: true }, signal)
      const works: PortfolioWork[] = []
      for (const summary of collection.works) {
        const { data } = await client.get<{ work: PortfolioWork; version: number }>(`${root(id)}/works/${encodeURIComponent(summary.id)}`, { signal })
        if (data.version !== collection.version || data.work.revision !== summary.revision) throw new PortfolioApiError(409, 'VERSION_CONFLICT')
        works.push({ ...data.work, artifacts: data.work.artifacts || [], credits: data.work.credits || [], internal_notes: { ...emptyNotes(), ...data.work.internal_notes } })
      }
      return { version: collection.version, enabled: collection.enabled, featured_work_id: collection.featured_work_id, works }
    } catch (error) { return rethrow(error) }
  }
  return {
    load,
    async save(id, draft, humanConfirmed) {
      const works = draft.works.map(work => ({
        client_id: work.id, id: work.revision > 0 ? work.id : null, expected_revision: work.revision > 0 ? work.revision : null,
        title: work.title, summary: work.summary, category: work.category.trim() || 'general', cover_asset_id: work.cover_asset_id,
        artifacts: work.artifacts.map(a => a.kind === 'asset' ? { kind: a.kind, label: a.label, asset_id: a.asset_id } : a.kind === 'link' ? { kind: a.kind, label: a.label, url: a.url } : { kind: a.kind, label: a.label, text: a.text }),
        example_prompt: work.example_prompt || null, credits: work.credits, internal_notes: work.internal_notes, visibility: work.visibility, archived: work.archived,
      }))
      try {
        await client.post(`${root(id)}/commit`, { expected_version: draft.version, enabled: draft.enabled, featured_work_id: draft.featured_work_id, confirm_publication: humanConfirmed, works })
        try { return await load(id) } catch { throw new PortfolioApiError(409, 'COMMITTED_RELOAD_REQUIRED') }
      } catch (error) { return rethrow(error) }
    },
    async preview(id, signal) {
      try {
        const collection = await pages(publicRoot(id), {}, signal)
        const works: PublicPortfolioWork[] = []
        for (const summary of collection.works) {
          const { data } = await client.get<{ work: PublicPortfolioWork; version: number }>(`${publicRoot(id)}/works/${encodeURIComponent(summary.id)}`, { signal })
          if (data.version !== collection.version) throw new PortfolioApiError(409, 'VERSION_CONFLICT')
          const w = data.work
          works.push({ id: w.id, title: w.title, summary: w.summary, category: w.category, cover_url: w.cover_url, artifacts: (w.artifacts || []).map(a => ({ kind: a.kind, label: a.label, url: a.url, asset_id: a.asset_id, text: a.text })), example_prompt: w.example_prompt, credits: (w.credits || []).map(c => ({ ai_instance_id: c.ai_instance_id, role: c.role })) })
        }
        return { enabled: collection.enabled, featured_work_id: collection.featured_work_id, works }
      } catch (error) {
        if ((error as { response?: { status: number } }).response?.status === 404) return { enabled: false, featured_work_id: null, works: [] }
        return rethrow(error)
      }
    },
    async upload(id, file) {
      if (!['image/png', 'image/jpeg', 'image/webp', 'application/pdf', 'text/plain', 'application/zip'].includes(file.type) || file.size > 8 * 1024 * 1024 || !file.size) throw new PortfolioApiError(422, 'INVALID_FILE')
      const content_base64 = await new Promise<string>((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(',')[1]); reader.onerror = () => reject(reader.error); reader.readAsDataURL(file) })
      try { return (await client.post<PortfolioAsset>(`${root(id)}/assets`, { filename: file.name, mime_type: file.type, content_base64 })).data } catch (error) { return rethrow(error) }
    },
    async deleteAsset(id, assetId) {
      try { await client.delete(`${root(id)}/assets/${encodeURIComponent(assetId)}`) } catch (error) { return rethrow(error) }
    },
    async assetBlob(url) {
      if (!isPortfolioAssetPath(url)) throw new PortfolioApiError(422, 'INVALID_ASSET_PATH')
      try { return (await client.get<Blob>(url.replace(/^\/api\/v1/, ''), { responseType: 'blob' })).data } catch (error) { return rethrow(error) }
    },
  }
}
export const portfolioApi = createPortfolioApi(apiClient.client)
