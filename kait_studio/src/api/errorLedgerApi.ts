import type { AxiosInstance } from 'axios'

import apiClient from './client'
import type {
  ErrorLedgerAckRequest,
  ErrorLedgerAckResponse,
  ErrorLedgerGroup,
  ErrorLedgerQuery,
  ErrorLedgerResponse,
} from './errorLedger.contract'

const LEDGER_PATH = '/system/error-ledger'

export interface ErrorLedgerApi {
  readLedger(query?: ErrorLedgerQuery, options?: { signal?: AbortSignal }): Promise<ErrorLedgerResponse>
  readGroup(
    fingerprint: string,
    query?: Pick<ErrorLedgerQuery, 'sinceSeconds' | 'includeWarningTier'>,
    options?: { signal?: AbortSignal },
  ): Promise<ErrorLedgerGroup>
  acknowledge(request: ErrorLedgerAckRequest): Promise<ErrorLedgerAckResponse>
}

export function createErrorLedgerApi(client: AxiosInstance): ErrorLedgerApi {
  return {
    async readLedger(query = {}, options = {}) {
      const params: Record<string, unknown> = {}
      if (query.sinceSeconds != null) params.since_seconds = query.sinceSeconds
      if (query.includeWarningTier != null) params.include_warning_tier = query.includeWarningTier
      if (query.limit != null) params.limit = query.limit
      if (query.detail) params.detail = query.detail
      const response = await client.get<ErrorLedgerResponse>(LEDGER_PATH, {
        params,
        signal: options.signal,
      })
      return response.data
    },

    async readGroup(fingerprint, query = {}, options = {}) {
      const params: Record<string, unknown> = {}
      if (query.sinceSeconds != null) params.since_seconds = query.sinceSeconds
      if (query.includeWarningTier != null) params.include_warning_tier = query.includeWarningTier
      const response = await client.get<ErrorLedgerGroup>(
        `${LEDGER_PATH}/groups/${encodeURIComponent(fingerprint)}`,
        { params, signal: options.signal },
      )
      return response.data
    },

    async acknowledge(request) {
      // No client-side watermark: the backend re-reads the group and stamps what
      // it measured, so a stale panel cannot under-report what was seen.
      const response = await client.post<ErrorLedgerAckResponse>(`${LEDGER_PATH}/acks`, request)
      return response.data
    },
  }
}

export const errorLedgerApi = createErrorLedgerApi(apiClient.client)

export default errorLedgerApi
