export interface AppPreviewStartLease {
  release: () => void
}

export interface AppPreviewStartTicket {
  promise: Promise<AppPreviewStartLease>
  cancel: () => void
}


export type AppPreviewStartRequester = (priority?: number) => AppPreviewStartTicket

type QueuedStart = {
  priority: number
  order: number
  resolve: (lease: AppPreviewStartLease) => void
  cancelled: boolean
  release?: () => void
}

/**
 * Bounds expensive preview runtime cold starts for one App Hub lifetime.
 *
 * Active leases are never preempted. Higher-priority work only moves ahead of
 * queued work, while cancellation and idempotent release keep unmounted cards
 * from consuming future capacity.
 */
export class AppPreviewStartScheduler {
  private readonly queue: QueuedStart[] = []

  private activeCount = 0

  private nextOrder = 0

  private readonly maxConcurrent: number

  constructor(maxConcurrent = 2) {
    this.maxConcurrent = Math.max(1, Math.floor(maxConcurrent))
  }

  request(priority = 0): AppPreviewStartTicket {
    let resolveLease: (lease: AppPreviewStartLease) => void = () => undefined
    const queued: QueuedStart = {
      priority,
      order: this.nextOrder,
      resolve: (lease) => resolveLease(lease),
      cancelled: false,
    }
    this.nextOrder += 1

    const promise = new Promise<AppPreviewStartLease>((resolve) => {
      resolveLease = resolve
    })
    this.queue.push(queued)
    this.queue.sort((left, right) => right.priority - left.priority || left.order - right.order)
    this.drain()

    return {
      promise,
      cancel: () => {
        if (queued.cancelled) return
        queued.cancelled = true
        queued.release?.()
        this.drain()
      },
    }
  }

  private drain(): void {
    while (this.activeCount < this.maxConcurrent && this.queue.length > 0) {
      const queued = this.queue.shift()
      if (!queued || queued.cancelled) continue

      this.activeCount += 1
      let released = false
      const release = () => {
        if (released) return
        released = true
        this.activeCount -= 1
        this.drain()
      }
      queued.release = release
      queued.resolve({ release })
    }
  }
}
