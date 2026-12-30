import type { AxiosInstance } from 'axios'

/**
 * Session-scoped settlement lookup for detached background tool tasks.
 *
 * The terminal wake that settles a `background_running` ACK is a
 * model-context-only user row, so it never reaches the visible history Studio
 * renders. This endpoint resolves only the task ids already shown as pending
 * ACKs against the execution journal's terminal facts; absence means "not yet
 * settled", never "active".
 */
export function createBackgroundTaskActivityApi(client: AxiosInstance) {
  return {
    async getSessionBackgroundTaskActivity(
      sessionId: string,
      taskIds: string[],
      signal?: AbortSignal,
    ): Promise<Record<string, 'terminal'>> {
      const params = new URLSearchParams()
      for (const id of taskIds) params.append('task_id', id)
      const response = await client.get<Record<string, 'terminal'>>(
        `/conversation/sessions/${encodeURIComponent(sessionId)}/activity/background-tasks`,
        { params, signal, timeout: 5_000 },
      )
      return response.data
    },
  }
}

export type BackgroundTaskActivityApi = ReturnType<typeof createBackgroundTaskActivityApi>
