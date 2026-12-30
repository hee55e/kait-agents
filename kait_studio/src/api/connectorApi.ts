import type { AxiosInstance } from 'axios'
import type { ConnectorConfigPresetCollection, ConnectorConfigPresetWrite, ConnectorPresetContents, ConnectorPresetResult } from './connectorConfigPresets.contract'

import type {
  ConnectorConnectionBinding,
  ConnectorConnectionBindingListResponse,
  ConnectorConnectionBindingRequest,
  ConnectorProfileAssignment,
  ConnectorProfileAssignmentRequest,
  ConnectorProfileCreateRequest,
  ConnectorProfileCreateResponse,
  ConnectorProfileDetail,
  ConnectorProfileEffectivePreview,
  ConnectorProfileEffectivePreviewRequest,
  ConnectorProfileListResponse,
  ConnectorProfileMetadataUpdateRequest,
  ConnectorProfilePortablePayload,
  ConnectorProfileRevision,
  ConnectorProfileRevisionCreateRequest,
  ConnectorProfileSummary,
  ConnectorUseSiteOverride,
  ConnectorUseSiteOverrideListResponse,
  ConnectorUseSiteOverrideUpsertRequest,
} from './connectorProfiles.contract'
import type {
  ConnectorDetail,
  ConnectorListResponse,
  ConnectorTokenResponse,
  ConnectorToolsResponse,
  CredentialsStatus,
  OAuthAttemptCancelResponse,
  OAuthStartResponse,
} from './integrationOps.contract'

export interface LocalMcpRuntimePolicy {
  enabled: boolean
  supported: boolean
  scope: 'installation_owner'
  host?: { device_label: string }
  risk_warning?: string
}
export interface LocalMcpApproval {
  status: string
  review_id?: string
  expires_at?: number
  risk_warning: string
  contract?: {
    version: number
    owner_id: string
    connector_id: string
    command: string
    args: string[]
    cwd: string
    executable_sha256: string
    environment: Record<string, unknown>
    host: { device_label: string; installation_id: string; machine_account_id: string; runtime_root: string }
    [key: string]: unknown
  }
}

/** Mirrors the backend ConnectorCreateRequest, not catalog Connector metadata. */
export interface ConnectorCreateRequest {
  display_name: string
  description?: string | null
  icon_url?: string | null
  transport?: 'sse' | 'http' | 'stdio'
  command?: string | null
  args?: string[] | null
  env?: Record<string, string> | null
  mcp_server_url?: string | null
  auth_type?: string
  auth_token?: string | null
}

export interface ConnectorCreateResponse {
  connector_id: string
  definition_id: string
  connector_instance_id: string
  display_name: string
  tool_count: number
  created_tools: string[]
  updated_tools: string[]
}

/** Compatibility name; creation uses the same canonical wire contract. */
export type CreateCustomConnectorData = ConnectorCreateRequest

export interface ConnectorCredentialField {
  key: string
  label: string
  env: string
  input_type: string
  required: boolean
  secret: boolean
  help_text: string
}

export interface ConnectorCredentialsStatus extends CredentialsStatus {
  auth_mode?: string
  credential_fields?: ConnectorCredentialField[]
}

export function createConnectorApi(client: AxiosInstance) {
  const profileRoot = '/connectors/profiles'
  const createConnector = async (data: ConnectorCreateRequest): Promise<ConnectorCreateResponse> => {
    const response = await client.post<ConnectorCreateResponse>('/connectors', data)
    return response.data
  }

  return {
    async listConnectorConfigPresets(): Promise<ConnectorConfigPresetCollection> {
      return (await client.get<ConnectorConfigPresetCollection>('/connectors/config-presets')).data
    },
    async createConnectorConfigPreset(payload: ConnectorConfigPresetWrite): Promise<ConnectorConfigPresetCollection> {
      return (await client.post<ConnectorConfigPresetCollection>('/connectors/config-presets', payload)).data
    },
    async updateConnectorConfigPreset(id: string, payload: Partial<ConnectorConfigPresetWrite>): Promise<ConnectorConfigPresetCollection> {
      return (await client.patch<ConnectorConfigPresetCollection>(`/connectors/config-presets/${encodeURIComponent(id)}`, payload)).data
    },
    async deleteConnectorConfigPreset(id: string): Promise<ConnectorConfigPresetCollection> {
      return (await client.delete<ConnectorConfigPresetCollection>(`/connectors/config-presets/${encodeURIComponent(id)}`)).data
    },
    async setDefaultConnectorConfigPreset(id: string | null): Promise<ConnectorConfigPresetCollection> {
      return (await client.put<ConnectorConfigPresetCollection>('/connectors/config-presets/default', { preset_id: id })).data
    },
    async captureConnectorConfigPreset(payload: { processor_id: string; ai_instance_id?: string; node_id?: string }): Promise<ConnectorPresetResult> {
      return (await client.post<ConnectorPresetResult>('/connectors/config-presets/capture', payload)).data
    },
    async previewConnectorConfigPreset(payload: { preset_id?: string; contents?: ConnectorPresetContents; target?: ConnectorPresetContents; mode: 'replace' | 'merge' }): Promise<ConnectorPresetResult> {
      return (await client.post<ConnectorPresetResult>('/connectors/config-presets/preview', payload)).data
    },
    async createConnectorProfile(payload: ConnectorProfileCreateRequest): Promise<ConnectorProfileCreateResponse> {
      const response = await client.post<ConnectorProfileCreateResponse>(profileRoot, payload)
      return response.data
    },
    async listConnectorProfiles(): Promise<ConnectorProfileListResponse> {
      const response = await client.get<ConnectorProfileListResponse>(profileRoot)
      return response.data
    },
    async importConnectorProfile(payload: ConnectorProfilePortablePayload): Promise<ConnectorProfileCreateResponse> {
      const response = await client.post<ConnectorProfileCreateResponse>(`${profileRoot}/import`, payload)
      return response.data
    },
    async previewEffectiveConnectorProfile(
      payload: ConnectorProfileEffectivePreviewRequest,
    ): Promise<ConnectorProfileEffectivePreview> {
      const response = await client.post<ConnectorProfileEffectivePreview>(`${profileRoot}/effective-preview`, payload)
      return response.data
    },
    async getConnectorProfile(profileId: string): Promise<ConnectorProfileDetail> {
      const response = await client.get<ConnectorProfileDetail>(`${profileRoot}/${encodeURIComponent(profileId)}`)
      return response.data
    },
    async updateConnectorProfileMetadata(
      profileId: string,
      payload: ConnectorProfileMetadataUpdateRequest,
    ): Promise<ConnectorProfileSummary> {
      const response = await client.patch<ConnectorProfileSummary>(
        `${profileRoot}/${encodeURIComponent(profileId)}`,
        payload,
      )
      return response.data
    },
    async deleteConnectorProfile(profileId: string): Promise<void> {
      await client.delete(`${profileRoot}/${encodeURIComponent(profileId)}`)
    },
    async listConnectorProfileRevisions(profileId: string): Promise<ConnectorProfileRevision[]> {
      const response = await client.get<ConnectorProfileRevision[]>(
        `${profileRoot}/${encodeURIComponent(profileId)}/revisions`,
      )
      return response.data
    },
    async createConnectorProfileRevision(
      profileId: string,
      payload: ConnectorProfileRevisionCreateRequest,
    ): Promise<ConnectorProfileRevision> {
      const response = await client.post<ConnectorProfileRevision>(
        `${profileRoot}/${encodeURIComponent(profileId)}/revisions`,
        payload,
      )
      return response.data
    },
    async exportConnectorProfile(
      profileId: string,
      revisionId?: string | null,
    ): Promise<ConnectorProfilePortablePayload> {
      const response = await client.get<ConnectorProfilePortablePayload>(
        `${profileRoot}/${encodeURIComponent(profileId)}/export`,
        { params: revisionId ? { revision_id: revisionId } : undefined },
      )
      return response.data
    },
    async getAIConnectorProfileAssignment(aiInstanceId: string): Promise<ConnectorProfileAssignment | null> {
      const response = await client.get<ConnectorProfileAssignment | null>(
        `${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/assignment`,
      )
      return response.data
    },
    async assignAIConnectorProfile(
      aiInstanceId: string,
      payload: ConnectorProfileAssignmentRequest,
    ): Promise<ConnectorProfileAssignment> {
      const response = await client.put<ConnectorProfileAssignment>(
        `${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/assignment`,
        payload,
      )
      return response.data
    },
    async removeAIConnectorProfileAssignment(aiInstanceId: string): Promise<void> {
      await client.delete(`${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/assignment`)
    },
    async listAIConnectorConnectionBindings(aiInstanceId: string): Promise<ConnectorConnectionBindingListResponse> {
      const response = await client.get<ConnectorConnectionBindingListResponse>(
        `${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/connections`,
      )
      return response.data
    },
    async bindAIConnectorConnection(
      aiInstanceId: string,
      connectorId: string,
      payload: ConnectorConnectionBindingRequest,
    ): Promise<ConnectorConnectionBinding> {
      const response = await client.put<ConnectorConnectionBinding>(
        `${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/connections/${encodeURIComponent(connectorId)}`,
        payload,
      )
      return response.data
    },
    async removeAIConnectorConnectionBinding(aiInstanceId: string, connectorId: string): Promise<void> {
      await client.delete(
        `${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/connections/${encodeURIComponent(connectorId)}`,
      )
    },
    async listAIConnectorUseSiteOverrides(
      aiInstanceId: string,
      processorId?: string | null,
    ): Promise<ConnectorUseSiteOverrideListResponse> {
      const response = await client.get<ConnectorUseSiteOverrideListResponse>(
        `${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/overrides`,
        { params: processorId ? { processor_id: processorId } : undefined },
      )
      return response.data
    },
    async upsertAIConnectorUseSiteOverride(
      aiInstanceId: string,
      payload: ConnectorUseSiteOverrideUpsertRequest,
    ): Promise<ConnectorUseSiteOverride> {
      const response = await client.put<ConnectorUseSiteOverride>(
        `${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/overrides`,
        payload,
      )
      return response.data
    },
    async removeAIConnectorUseSiteOverride(aiInstanceId: string, overrideId: string): Promise<void> {
      await client.delete(
        `${profileRoot}/ai/${encodeURIComponent(aiInstanceId)}/overrides/${encodeURIComponent(overrideId)}`,
      )
    },
    async listAvailableConnectors(): Promise<ConnectorListResponse> {
      const response = await client.get<ConnectorListResponse>('/connectors?state=available')
      return response.data
    },
    async listActiveConnectors(): Promise<ConnectorListResponse> {
      const response = await client.get<ConnectorListResponse>('/connectors?state=active')
      return response.data
    },
    async listAllConnectors(): Promise<ConnectorListResponse> {
      const response = await client.get<ConnectorListResponse>('/connectors?state=all')
      return response.data
    },
    async getConnectorDetail(connectorId: string): Promise<ConnectorDetail> {
      const response = await client.get<ConnectorDetail>(`/connectors/${connectorId}`)
      return response.data
    },
    async listConnectorTools(connectorId: string): Promise<ConnectorToolsResponse> {
      const response = await client.get<ConnectorToolsResponse>(`/connectors/${connectorId}/tools`)
      return response.data
    },
    async registerConnectorTool(connectorId: string, toolName: string): Promise<{ success: boolean }> {
      const response = await client.post<{ success: boolean }>(`/connectors/${connectorId}/tools/register`, {
        tool_name: toolName,
      })
      return response.data
    },
    async removeConnectorTool(connectorId: string, toolName: string): Promise<{ success: boolean }> {
      const response = await client.delete<{ success: boolean }>(`/connectors/${connectorId}/tools/${toolName}`)
      return response.data
    },
    async disconnectConnector(connectorId: string): Promise<{ success: boolean }> {
      const response = await client.delete<{ success: boolean }>(`/connectors/${connectorId}`)
      return response.data
    },
    async startConnectorOAuth(connectorId: string): Promise<OAuthStartResponse> {
      const response = await client.post<OAuthStartResponse>(`/connectors/auth/${connectorId}/start`)
      return response.data
    },
    async cancelConnectorOAuthAttempt(
      connectorId: string,
      oauthAttemptId: string,
    ): Promise<OAuthAttemptCancelResponse> {
      const response = await client.post<OAuthAttemptCancelResponse>(
        `/connectors/auth/${connectorId}/attempt/cancel`,
        { oauth_attempt_id: oauthAttemptId },
      )
      return response.data
    },
    async setConnectorCredentials(
      connectorId: string,
      credentials: { client_id: string; client_secret: string; redirect_uri?: string },
    ): Promise<{ success: boolean }> {
      const response = await client.post<{ success: boolean }>(`/connectors/${connectorId}/credentials`, credentials)
      return response.data
    },
    async setConnectorStaticCredentials(
      connectorId: string,
      credentials: Record<string, string>,
    ): Promise<{ success: boolean }> {
      const response = await client.post<{ success: boolean }>(`/connectors/${connectorId}/credentials`, { credentials })
      return response.data
    },
    async getConnectorCredentialsStatus(connectorId: string): Promise<ConnectorCredentialsStatus> {
      const response = await client.get<ConnectorCredentialsStatus>(`/connectors/${connectorId}/credentials/status`)
      return response.data
    },
    async deleteConnectorCredentials(connectorId: string): Promise<{ success: boolean }> {
      const response = await client.delete<{ success: boolean }>(`/connectors/${connectorId}/credentials`)
      return response.data
    },
    createConnectorDirect: createConnector,
    createCustomConnector: createConnector,
    async getLocalMcpRuntimePolicy(): Promise<LocalMcpRuntimePolicy> {
      return (await client.get<LocalMcpRuntimePolicy>('/tools/mcp/local-approvals/runtime-policy')).data
    },
    async enableLocalMcpRuntimePolicy(): Promise<LocalMcpRuntimePolicy> {
      return (await client.put<LocalMcpRuntimePolicy>('/tools/mcp/local-approvals/runtime-policy', { accept_code_execution: true })).data
    },
    async disableLocalMcpRuntimePolicy(): Promise<LocalMcpRuntimePolicy> {
      return (await client.delete<LocalMcpRuntimePolicy>('/tools/mcp/local-approvals/runtime-policy')).data
    },
    async getLocalMcpApproval(connectorId: string): Promise<LocalMcpApproval> {
      return (await client.get<LocalMcpApproval>(`/tools/mcp/local-approvals/${encodeURIComponent(connectorId)}`)).data
    },
    async previewLocalMcpApproval(connectorId: string): Promise<LocalMcpApproval> {
      return (await client.post<LocalMcpApproval>(`/tools/mcp/local-approvals/${encodeURIComponent(connectorId)}/preview`)).data
    },
    async approveLocalMcp(connectorId: string, reviewId: string): Promise<LocalMcpApproval> {
      return (await client.post<LocalMcpApproval>(`/tools/mcp/local-approvals/${encodeURIComponent(connectorId)}/approve`, {
        review_id: reviewId, accept_code_execution: true,
      })).data
    },
    async revokeLocalMcpApproval(connectorId: string): Promise<LocalMcpApproval> {
      return (await client.delete<LocalMcpApproval>(`/tools/mcp/local-approvals/${encodeURIComponent(connectorId)}`)).data
    },
    async registerAllMCPTools(connectorId: string): Promise<{
      status: 'registered'
      connector_id: string
      tool_count: number | null
      message: string
      warning?: string
    }> {
      const response = await client.post<{
        status: 'registered'
        connector_id: string
        tool_count: number | null
        message: string
        warning?: string
      }>(`/connectors/${connectorId}/mcp/register`)
      return response.data
    },
    async removeAllMCPTools(connectorId: string): Promise<{
      status: 'removed'
      connector_id: string
      removed_tools: string[]
      removed_count: number
      message: string
    }> {
      const response = await client.delete<{
        status: 'removed'
        connector_id: string
        removed_tools: string[]
        removed_count: number
        message: string
      }>(`/connectors/${connectorId}/mcp/tools`)
      return response.data
    },
    async saveConnectorTokenToEnv(connectorId: string, envVarName: string): Promise<{ success: boolean }> {
      const response = await client.post<{ success: boolean }>(`/connectors/${connectorId}/save-to-env`, {
        env_var_name: envVarName,
      })
      return response.data
    },
    async setConnectorToken(
      connectorId: string,
      token: string,
      runtimeEnvOverrides?: Record<string, string>,
    ): Promise<ConnectorTokenResponse> {
      const response = await client.post<ConnectorTokenResponse>(`/connectors/${connectorId}/token`, {
        token,
        runtime_env_overrides: runtimeEnvOverrides || undefined,
      })
      return response.data
    },
    async getConnectorTokenStatus(connectorId: string): Promise<CredentialsStatus> {
      const response = await client.get<CredentialsStatus>(`/connectors/${connectorId}/token/status`)
      return response.data
    },
  }
}

export type ConnectorApi = ReturnType<typeof createConnectorApi>
