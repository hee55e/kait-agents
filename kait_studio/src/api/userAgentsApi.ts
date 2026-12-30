import type { AxiosInstance } from 'axios'

import type {
  AvailableAgentTypeListResponse,
  ProcessorAgentBulkBindingMode,
  ProcessorAgentBulkBindingResponse,
  ProcessorAgentProfileConfig,
  ProcessorAgentProfileResponse,
} from './agents.contract'

export interface UserAgentsApi {
  listAvailableAgentTypes(
    processorId?: string | null,
    projectRoot?: string | null,
  ): Promise<AvailableAgentTypeListResponse>
  getProcessorAgentProfile(processorId: string): Promise<ProcessorAgentProfileResponse>
  replaceProcessorAgentProfile(
    processorId: string,
    agents: ProcessorAgentProfileConfig,
  ): Promise<ProcessorAgentProfileResponse>
  setProcessorAgentSurface(processorId: string, enabled: boolean): Promise<ProcessorAgentProfileResponse>
  setProcessorAgentBinding(
    agentType: string,
    processorId: string,
    enabled: boolean,
  ): Promise<ProcessorAgentProfileResponse & { success: boolean }>
  setProcessorAgentBindingsBulk(
    processorId: string,
    agentTypes: string[],
    mode: ProcessorAgentBulkBindingMode,
    enableSurface?: boolean,
  ): Promise<ProcessorAgentBulkBindingResponse>
}

export function createUserAgentsApi(client: AxiosInstance): UserAgentsApi {
  return {
    async listAvailableAgentTypes(processorId = null, projectRoot = null) {
      const params = {
        ...(processorId && { processor_id: processorId }),
        ...(projectRoot && { project_root: projectRoot }),
      }
      const response = await client.get<AvailableAgentTypeListResponse>('/user/agents/available', { params })
      return response.data
    },

    async getProcessorAgentProfile(processorId) {
      const response = await client.get<ProcessorAgentProfileResponse>(
        `/user/agents/processors/${encodeURIComponent(processorId)}/profile`,
      )
      return response.data
    },

    async replaceProcessorAgentProfile(processorId, agents) {
      const response = await client.put<ProcessorAgentProfileResponse>(
        `/user/agents/processors/${encodeURIComponent(processorId)}/profile`,
        { agents },
      )
      return response.data
    },

    async setProcessorAgentSurface(processorId, enabled) {
      const response = await client.post<ProcessorAgentProfileResponse>(
        `/user/agents/processors/${encodeURIComponent(processorId)}/surface`,
        { enabled },
      )
      return response.data
    },

    async setProcessorAgentBinding(agentType, processorId, enabled) {
      const response = await client.post<ProcessorAgentProfileResponse & { success: boolean }>(
        `/user/agents/${encodeURIComponent(agentType)}/processors/${encodeURIComponent(processorId)}/binding`,
        null,
        { params: { enabled } },
      )
      return response.data
    },

    async setProcessorAgentBindingsBulk(processorId, agentTypes, mode, enableSurface) {
      const response = await client.post<ProcessorAgentBulkBindingResponse>(
        `/user/agents/processors/${encodeURIComponent(processorId)}/bindings/bulk`,
        {
          agent_types: agentTypes,
          mode,
          ...(enableSurface !== undefined && { enable_surface: enableSurface }),
        },
      )
      return response.data
    },
  }
}
