import type { AxiosInstance } from 'axios'

import type {
  AvailableSkill,
  AvailableSkillListResponse,
  AvailableSkillPackage,
  AvailableSkillPackageFile,
  CreateUserSkillData,
  ProcessorSkillBindingResponse,
  ProcessorSkillBulkBindingMode,
  ProcessorSkillBulkBindingResponse,
  SkillRatingListResponse,
  SkillRatingRecord,
  SkillRatingSummaryResponse,
  SkillCommentDeleteResponse,
  SkillCommentListResponse,
  SkillCommentReactionResponse,
  SkillCommentRecord,
  SkillIconRecord,
  UpdateUserSkillData,
  UserSkill,
  UserSkillListResponse,
} from './skills.contract'

interface UserSkillListOptions {
  creatorAiId?: string | null
  creationOrigin?: string | null
}

interface AvailableSkillListOptions {
  processorId?: string | null
  category?: string | null
  tag?: string | null
  groupBy?: string | null
  workDomain?: string | null

  query?: string | null
  creatorAiId?: string | null
  creationOrigin?: string | null
}

interface AvailableSkillRequestOptions {
  signal?: AbortSignal
  processorId?: string | null
}

interface ProcessorSkillBindingOptions {
  requireUserSkillExists?: boolean
}

export interface SkillFavoritesResponse { skill_names: string[] }

export interface SkillRatingVoteRequest {
  name: string
  verdict: 'like' | 'dislike'
  revision?: string | null
  note?: string | null
}

export interface SkillCommentCreateRequest {
  name: string
  body: string
  parent_id?: string | null
}

export interface UserSkillsApi {

  getSkillFavorites(): Promise<SkillFavoritesResponse>
  setSkillFavorite(skillName: string, favorite: boolean, projectRoot?: string | null, options?: AvailableSkillRequestOptions): Promise<SkillFavoritesResponse>
  getSkillRatingSummary(): Promise<SkillRatingSummaryResponse>
  setSkillRating(request: SkillRatingVoteRequest): Promise<SkillRatingRecord>
  clearSkillRating(skillName: string): Promise<SkillRatingRecord>
  listSkillComments(skillName?: string | null, limit?: number): Promise<SkillCommentListResponse>
  createSkillComment(request: SkillCommentCreateRequest): Promise<SkillCommentRecord>
  deleteSkillComment(commentId: string): Promise<SkillCommentDeleteResponse>
  setSkillCommentReaction(commentId: string, reaction: string): Promise<SkillCommentReactionResponse>
  setSkillIcon(skillName: string, iconUrl: string): Promise<SkillIconRecord>
  clearSkillIcon(skillName: string): Promise<SkillIconRecord>
  listUserSkills(category?: string | null, isActive?: boolean, options?: UserSkillListOptions): Promise<UserSkill[]>
  listAvailableSkills(projectRoot?: string | null, options?: AvailableSkillListOptions): Promise<AvailableSkillListResponse>
  getAvailableSkill(
    skillName: string,
    projectRoot?: string | null,
    options?: AvailableSkillRequestOptions,
  ): Promise<AvailableSkill>
  getAvailableSkillPackage(
    skillName: string,
    projectRoot?: string | null,
    options?: AvailableSkillRequestOptions,
  ): Promise<AvailableSkillPackage>
  getAvailableSkillPackageFile(
    skillName: string,
    path: string,
    projectRoot?: string | null,
    options?: AvailableSkillRequestOptions,
  ): Promise<AvailableSkillPackageFile>
  getUserSkill(skillId: string): Promise<UserSkill>
  createUserSkill(skillData: CreateUserSkillData): Promise<UserSkill>
  updateUserSkill(skillId: string, skillData: UpdateUserSkillData): Promise<UserSkill>
  deleteUserSkill(skillId: string): Promise<{ success?: boolean; message?: string }>
  setProcessorSkillBinding(
    skillName: string,
    processorId: string,
    enabled: boolean,
    options?: ProcessorSkillBindingOptions,
  ): Promise<ProcessorSkillBindingResponse>
  setProcessorSkillBindingsBulk(
    processorId: string,
    skillNames: string[],
    mode: ProcessorSkillBulkBindingMode,
    options?: ProcessorSkillBindingOptions,
  ): Promise<ProcessorSkillBulkBindingResponse>
}

function applyAvailableSkillScope(
  params: Record<string, unknown>,
  projectRoot?: string | null,
  processorId?: string | null,
): void {
  const normalizedProcessorId = typeof processorId === 'string' ? processorId.trim() : ''
  if (normalizedProcessorId) {
    params.processor_id = normalizedProcessorId
  }
  // Preserve client-local hints; server policy never treats this as authority.
  if (projectRoot) params.project_root = projectRoot
}

export function createUserSkillsApi(client: AxiosInstance): UserSkillsApi {
  return {

    async getSkillFavorites() {
      const response = await client.get<SkillFavoritesResponse>('/user/skills/favorites')
      return response.data
    },
    async setSkillFavorite(skillName, favorite, projectRoot, options) {
      const params: Record<string, unknown> = {}
      applyAvailableSkillScope(params, projectRoot, options?.processorId)
      const response = await client.put<SkillFavoritesResponse>(
        `/user/skills/favorites/${encodeURIComponent(skillName)}`, { favorite }, { params },
      )
      return response.data
    },
    async getSkillRatingSummary() {
      const response = await client.get<SkillRatingSummaryResponse>('/user/skills/ratings/summary')
      return response.data
    },
    async setSkillRating(request) {
      const response = await client.put<SkillRatingRecord>('/user/skills/ratings/vote', request)
      return response.data
    },
    async clearSkillRating(skillName) {
      const response = await client.delete<SkillRatingRecord>('/user/skills/ratings/vote', {
        params: { name: skillName },
      })
      return response.data
    },
    async listSkillComments(skillName = null, limit = 200) {
      const params: Record<string, unknown> = { limit }
      if (skillName) params.name = skillName
      const response = await client.get<SkillCommentListResponse>('/user/skills/comments/list', { params })
      return response.data
    },
    async createSkillComment(request) {
      const response = await client.post<SkillCommentRecord>('/user/skills/comments/comment', request)
      return response.data
    },
    async deleteSkillComment(commentId) {
      const response = await client.delete<SkillCommentDeleteResponse>('/user/skills/comments/comment', {
        params: { comment_id: commentId },
      })
      return response.data
    },
    async setSkillCommentReaction(commentId, reaction) {
      const response = await client.put<SkillCommentReactionResponse>('/user/skills/comments/reaction', {
        comment_id: commentId,
        reaction,
      })
      return response.data
    },
    async setSkillIcon(skillName, iconUrl) {
      const response = await client.put<SkillIconRecord>('/user/skills/icons/icon', {
        name: skillName,
        icon_url: iconUrl,
      })
      return response.data
    },
    async clearSkillIcon(skillName) {
      const response = await client.delete<SkillIconRecord>('/user/skills/icons/icon', {
        params: { name: skillName },
      })
      return response.data
    },
    async listUserSkills(category = null, isActive = true, options) {
      const params: Record<string, unknown> = { is_active: isActive }
      if (category) params.category = category
      if (options?.creatorAiId) params.creator_ai_id = options.creatorAiId
      if (options?.creationOrigin) params.creation_origin = options.creationOrigin
      const response = await client.get<UserSkillListResponse | UserSkill[]>('/user/skills', { params })
      const payload = response.data
      if (Array.isArray(payload)) return payload
      return payload && typeof payload === 'object' && Array.isArray(payload.skills) ? payload.skills : []
    },

    async listAvailableSkills(projectRoot = null, options) {
      const params: Record<string, unknown> = {
        ...(options?.category && { category: options.category }),
        ...(options?.tag && { tag: options.tag }),
        ...(options?.groupBy && { group_by: options.groupBy }),
        ...(options?.workDomain && { work_domain: options.workDomain }),

        ...(options?.query && { query: options.query }),
        ...(options?.creatorAiId && { creator_ai_id: options.creatorAiId }),
        ...(options?.creationOrigin && { creation_origin: options.creationOrigin }),
      }
      applyAvailableSkillScope(params, projectRoot, options?.processorId)
      const response = await client.get<AvailableSkillListResponse | AvailableSkill[]>('/user/skills/available', { params })
      const payload = response.data
      if (Array.isArray(payload)) {
        return { skills: payload, total: payload.length }
      }
      return payload && typeof payload === 'object' && Array.isArray(payload.skills)
        ? payload
        : { skills: [], total: 0 }
    },

    async getAvailableSkill(skillName, projectRoot = null, options = {}) {
      const params: Record<string, unknown> = {}
      applyAvailableSkillScope(params, projectRoot, options.processorId)
      const response = await client.get<AvailableSkill>(`/user/skills/available/${encodeURIComponent(skillName)}`, {
        params,
        signal: options.signal,
      })
      return response.data
    },

    async getAvailableSkillPackage(skillName, projectRoot = null, options = {}) {
      const params: Record<string, unknown> = {}
      applyAvailableSkillScope(params, projectRoot, options.processorId)
      const response = await client.get<AvailableSkillPackage>(
        `/user/skills/available/${encodeURIComponent(skillName)}/package`,
        { params, signal: options.signal },
      )
      return response.data
    },

    async getAvailableSkillPackageFile(skillName, path, projectRoot = null, options = {}) {
      const params: Record<string, unknown> = { path }
      applyAvailableSkillScope(params, projectRoot, options.processorId)
      const response = await client.get<AvailableSkillPackageFile>(
        `/user/skills/available/${encodeURIComponent(skillName)}/package/file`,
        { params, signal: options.signal },
      )
      return response.data
    },

    async getUserSkill(skillId) {
      const response = await client.get<UserSkill>(`/user/skills/${skillId}`)
      return response.data
    },

    async createUserSkill(skillData) {
      const response = await client.post<UserSkill>('/user/skills', skillData)
      return response.data
    },

    async updateUserSkill(skillId, skillData) {
      const response = await client.put<UserSkill>(`/user/skills/${skillId}`, skillData)
      return response.data
    },

    async deleteUserSkill(skillId) {
      const response = await client.delete<{ success?: boolean; message?: string }>(`/user/skills/${skillId}`)
      return response.data
    },

    async setProcessorSkillBinding(skillName, processorId, enabled, options = {}) {
      const response = await client.post<ProcessorSkillBindingResponse>(
        `/user/skills/${encodeURIComponent(skillName)}/processors/${encodeURIComponent(processorId)}/binding`,
        null,
        {
          params: {
            enabled,
            require_user_skill_exists: options.requireUserSkillExists ?? false,
          },
        },
      )
      return response.data
    },

    async setProcessorSkillBindingsBulk(processorId, skillNames, mode, options = {}) {
      const response = await client.post<ProcessorSkillBulkBindingResponse>(
        `/user/skills/processors/${encodeURIComponent(processorId)}/bindings/bulk`,
        {
          skill_names: skillNames,
          mode,
          require_user_skill_exists: options.requireUserSkillExists ?? false,
        },
      )
      return response.data
    },
  }
}
