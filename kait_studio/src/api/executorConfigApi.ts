import type { AxiosInstance } from 'axios'

import {
  AUXILIARY_INTELLIGENCE_ENDPOINT,
  type AuxiliaryIntelligenceSettings,
  type AuxiliaryIntelligenceSettingsResponse,
} from './auxiliaryIntelligence.contract'
import type {
  AttachmentSchema,
  CanvasWorkspaceStateResponse,
  CreateStylePresetResponse,
  CurrentPreferencesResponse,
  CurrentStylesResponse,
  DeleteStylePresetResponse,
  ExecutorConfig,
  ExecutorDefaults,
  PresetsResponse,
  SegmentStyle,
  SegmentTemplateSchema,
  StyleSchemaResponse,
  ToolAuthorizationDocumentResponse,
  ToolAuthorizationEffectiveRequest,
  ToolAuthorizationEffectiveResponse,
  ToolAuthorizationUpdateRequest,
  UpdateResponse,
  UserPreset,
} from './executorConfig.contract'

export function createExecutorConfigApi(client: AxiosInstance) {
  const root = '/users/me/executor-config'

  return {
    async getExecutorConfig(): Promise<ExecutorConfig> {
      const response = await client.get<ExecutorConfig>(`${root}/`)
      return response.data
    },
    async updateExecutorConfig(config: ExecutorConfig): Promise<ExecutorConfig> {
      const payload = { ...config }
      if (config.custom_settings) {
        // GET includes the policy, but only updateToolAuthorization may write it.
        payload.custom_settings = { ...config.custom_settings }
        delete payload.custom_settings.tool_authorization
        delete payload.custom_settings.auxiliary_intelligence
      }
      const response = await client.put<ExecutorConfig>(`${root}/`, payload)
      return response.data
    },
    async resetExecutorConfig(): Promise<ExecutorConfig> {
      const response = await client.post<ExecutorConfig>(`${root}/reset`)
      return response.data
    },
    // Save the settings object on its dedicated route, never as a generic JSON merge.
    async getAuxiliaryIntelligence(): Promise<AuxiliaryIntelligenceSettingsResponse> {
      const response = await client.get<AuxiliaryIntelligenceSettingsResponse>(AUXILIARY_INTELLIGENCE_ENDPOINT)
      return response.data
    },
    async updateAuxiliaryIntelligence(
      settings: AuxiliaryIntelligenceSettings,
    ): Promise<AuxiliaryIntelligenceSettingsResponse> {
      const response = await client.put<AuxiliaryIntelligenceSettingsResponse>(
        AUXILIARY_INTELLIGENCE_ENDPOINT,
        settings,
      )
      return response.data
    },
    async getExecutorDefaults(): Promise<ExecutorDefaults> {
      const response = await client.get<ExecutorDefaults>(`${root}/defaults`)
      return response.data
    },
    async getToolAuthorization(): Promise<ToolAuthorizationDocumentResponse> {
      const response = await client.get<ToolAuthorizationDocumentResponse>(`${root}/tool-authorization`)
      return response.data
    },
    async updateToolAuthorization(
      request: ToolAuthorizationUpdateRequest,
    ): Promise<ToolAuthorizationDocumentResponse> {
      const response = await client.put<ToolAuthorizationDocumentResponse>(`${root}/tool-authorization`, request)
      return response.data
    },
    async getEffectiveToolAuthorization(
      request: ToolAuthorizationEffectiveRequest,
    ): Promise<ToolAuthorizationEffectiveResponse> {
      const response = await client.post<ToolAuthorizationEffectiveResponse>(
        `${root}/tool-authorization/effective`,
        request,
      )
      return response.data
    },
    async getExecutorAttachmentSchema(): Promise<AttachmentSchema> {
      const response = await client.get<AttachmentSchema>(`${root}/attachment-schema`)
      return response.data
    },
    async getWorkspaceCanvasState(): Promise<CanvasWorkspaceStateResponse> {
      const response = await client.get<CanvasWorkspaceStateResponse>(`${root}/workspace-canvas-state`)
      return response.data
    },
    async updateWorkspaceCanvasState(
      state: Record<string, unknown> | null,
    ): Promise<CanvasWorkspaceStateResponse> {
      const response = await client.put<CanvasWorkspaceStateResponse>(`${root}/workspace-canvas-state`, { state })
      return response.data
    },
    async clearWorkspaceCanvasState(): Promise<CanvasWorkspaceStateResponse> {
      const response = await client.put<CanvasWorkspaceStateResponse>(`${root}/workspace-canvas-state`, { state: null })
      return response.data
    },
    async getSegmentStyleSchema(): Promise<StyleSchemaResponse> {
      const response = await client.get<StyleSchemaResponse>(`${root}/segment-styles/schema`)
      return response.data
    },
    async getCurrentSegmentStyles(): Promise<CurrentStylesResponse> {
      const response = await client.get<CurrentStylesResponse>(`${root}/segment-styles/current`)
      return response.data
    },
    async getStylePresets(): Promise<PresetsResponse> {
      const response = await client.get<PresetsResponse>(`${root}/style-presets`)
      return response.data
    },
    async updateSegmentStyle(
      typeName: string,
      style: Partial<SegmentStyle>,
    ): Promise<CurrentStylesResponse> {
      const response = await client.put<CurrentStylesResponse>(`${root}/segment-styles/${typeName}`, style)
      return response.data
    },
    async resetSegmentStyle(typeName: string): Promise<CurrentStylesResponse> {
      const response = await client.delete<CurrentStylesResponse>(`${root}/segment-styles/${typeName}`)
      return response.data
    },
    async createStylePreset(preset: Omit<UserPreset, 'id'>): Promise<CreateStylePresetResponse> {
      const response = await client.post<CreateStylePresetResponse>(`${root}/style-presets`, preset)
      return response.data
    },
    async deleteStylePreset(presetId: string): Promise<DeleteStylePresetResponse> {
      const response = await client.delete<DeleteStylePresetResponse>(`${root}/style-presets/${presetId}`)
      return response.data
    },
    async getSegmentTemplateSchema(): Promise<SegmentTemplateSchema> {
      const response = await client.get<SegmentTemplateSchema>(`${root}/segment-templates`)
      return response.data
    },
    async getCurrentSegmentTemplates(): Promise<CurrentPreferencesResponse> {
      const response = await client.get<CurrentPreferencesResponse>(`${root}/segment-templates/current`)
      return response.data
    },
    async updateSegmentTemplates(templates: Record<string, string>): Promise<UpdateResponse> {
      const response = await client.put<UpdateResponse>(`${root}/segment-templates`, templates)
      return response.data
    },
    async resetSegmentTemplate(typeName: string): Promise<UpdateResponse> {
      const response = await client.delete<UpdateResponse>(`${root}/segment-templates/${typeName}`)
      return response.data
    },
  }
}

export type ExecutorConfigApi = ReturnType<typeof createExecutorConfigApi>
