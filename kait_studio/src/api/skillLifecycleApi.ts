import type { AxiosInstance } from 'axios'

import type {
  SkillAdmissionDecisionRequest,
  SkillAdmissionDecisionResponse,
  SkillAdmissionDetail,
  SkillTrashListResponse,
  SkillTrashRecord,
  SkillUseListResponse,
  SkillUseRecord,
  SkillUseReviewRequest,
  SkillUseReviewResponse,
} from './skillLifecycle.contract'

const LIFECYCLE_PATH = '/user/skills/lifecycle'
const ADMISSION_PATH = '/user/skills/admission'

export interface SkillLifecycleApi {
  listTrash(options?: { limit?: number; offset?: number; signal?: AbortSignal }): Promise<SkillTrashListResponse>
  restoreRevision(revision: string): Promise<SkillTrashRecord>
  listUses(options?: { name?: string | null; limit?: number; signal?: AbortSignal }): Promise<SkillUseListResponse>
  reviewUse(useId: string, request: SkillUseReviewRequest): Promise<SkillUseReviewResponse>
  getAdmission(name: string, options?: { processorId?: string | null; signal?: AbortSignal }): Promise<SkillAdmissionDetail>
  decideAdmission(name: string, request: SkillAdmissionDecisionRequest, options?: { processorId?: string | null }): Promise<SkillAdmissionDecisionResponse>
}

export function createSkillLifecycleApi(client: AxiosInstance): SkillLifecycleApi {
  return {
    async listTrash(options = {}) {
      const params: Record<string, unknown> = {}
      if (options.limit != null) params.limit = options.limit
      if (options.offset != null) params.offset = options.offset
      const response = await client.get<SkillTrashListResponse>(`${LIFECYCLE_PATH}/trash`, {
        params,
        signal: options.signal,
      })
      return response.data
    },

    async restoreRevision(revision) {
      // Keyed by the content revision; there is no separate trash id.
      const response = await client.post<SkillTrashRecord>(
        `${LIFECYCLE_PATH}/trash/${encodeURIComponent(revision)}/restore`,
      )
      return response.data
    },

    async listUses(options = {}) {
      const params: Record<string, unknown> = {}
      const name = typeof options.name === 'string' ? options.name.trim() : ''
      if (name) params.name = name
      if (options.limit != null) params.limit = options.limit
      const response = await client.get<SkillUseListResponse>(`${LIFECYCLE_PATH}/uses`, {
        params,
        signal: options.signal,
      })
      return response.data
    },

    async reviewUse(useId, request) {
      const response = await client.post<SkillUseReviewResponse>(
        `${LIFECYCLE_PATH}/uses/${encodeURIComponent(useId)}/review`,
        request,
      )
      return response.data
    },

    async getAdmission(name, options = {}) {
      const params: Record<string, unknown> = {}
      const processorId = typeof options.processorId === 'string' ? options.processorId.trim() : ''
      if (processorId) params.processor_id = processorId
      const response = await client.get<SkillAdmissionDetail>(
        `${ADMISSION_PATH}/${encodeURIComponent(name)}`,
        { params, signal: options.signal },
      )
      return response.data
    },

    async decideAdmission(name, request, options = {}) {
      const params: Record<string, unknown> = {}
      const processorId = typeof options.processorId === 'string' ? options.processorId.trim() : ''
      if (processorId) params.processor_id = processorId
      // Never forward the Axios error: its config can retain the serialized password,
      // authentication headers and the transport's underlying request object.
      const body = { revision: request.revision, source_id: request.source_id, allow: request.allow,
        ...(request.allow ? { owner_password: request.owner_password } : {}) }
      try {
        const response = await client.post<SkillAdmissionDecisionResponse>(
          `${ADMISSION_PATH}/${encodeURIComponent(name)}`, body, { params },
        )
        if (response.config) response.config.data = undefined
        return response.data
      } catch (error) {
        type Config = { data?: unknown }
        const failure = error as { config?: Config; response?: { config?: Config; status?: number; data?: { detail?: unknown } } }
        for (const config of [failure?.config, failure?.response?.config]) {
          if (config && Object.getOwnPropertyDescriptor(config, 'data')?.writable) config.data = undefined
        }
        const status = failure?.response?.status
        const detail = failure?.response?.data?.detail
        const safe = typeof detail === 'string' && [
          'skill_reauthentication_required', 'skill_reauthentication_limited', 'skill_revision_changed', 'skill_not_reviewable',
        ].includes(detail) ? detail : 'skill_review_failed'
        throw Object.assign(new Error('skill_review_failed'), {
          response: { status: typeof status === 'number' ? status : 0, data: { detail: safe } },
        })
      } finally {
        delete body.owner_password
      }
    },
  }
}
