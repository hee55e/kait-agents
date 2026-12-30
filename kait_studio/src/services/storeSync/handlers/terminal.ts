import type { SyncEvent } from '../../eventBus'
import type { MainStore, StoreApiType } from '../types'

type TerminalOutputEvent = { session_id?: string; output?: string }
type TerminalExitEvent = { session_id?: string; exit_code?: number }

export function createTerminalSyncHandler(
  store: StoreApiType<MainStore>
): (event: SyncEvent) => void {
  return (event: SyncEvent): void => {
    const { appendTerminalOutput } = store.getState()

    if (event.eventType === 'terminal_output' && appendTerminalOutput) {
      const data = event.data as TerminalOutputEvent | undefined
      const sessionId = data?.session_id
      const output = data?.output
      if (sessionId && output) {
        appendTerminalOutput(sessionId, output)
      }
    }

    if (event.eventType === 'terminal_exit') {
      const { markTerminalExited } = store.getState()
      const data = event.data as TerminalExitEvent | undefined
      if (markTerminalExited && data?.session_id) {
        markTerminalExited(data.session_id, data.exit_code)
      }
    }
  }
}
