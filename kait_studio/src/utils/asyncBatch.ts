export interface SequentialBatchOptions {
  yieldEvery?: number
}

function resolveYieldEvery(options?: SequentialBatchOptions): number {
  const value = options?.yieldEvery
  if (typeof value !== 'number' || !Number.isFinite(value)) return 1
  return Math.max(0, Math.trunc(value))
}

export async function yieldToMainThread(): Promise<void> {
  await new Promise<void>((resolve) => {
    globalThis.setTimeout(() => resolve(), 0)
  })
}

export async function forEachSequential<T>(
  items: Iterable<T>,
  iteratee: (item: T, index: number) => void | Promise<void>,
  options?: SequentialBatchOptions,
): Promise<void> {
  const queue = Array.isArray(items) ? items : Array.from(items)
  const yieldEvery = resolveYieldEvery(options)

  for (let index = 0; index < queue.length; index += 1) {
    await iteratee(queue[index], index)
    if (yieldEvery > 0 && index < queue.length - 1 && (index + 1) % yieldEvery === 0) {
      await yieldToMainThread()
    }
  }
}

export async function mapSequential<T, TResult>(
  items: Iterable<T>,
  mapper: (item: T, index: number) => TResult | Promise<TResult>,
  options?: SequentialBatchOptions,
): Promise<TResult[]> {
  const results: TResult[] = []

  await forEachSequential(
    items,
    async (item, index) => {
      results.push(await mapper(item, index))
    },
    options,
  )

  return results
}

export async function mapSequentialSettled<T, TResult>(
  items: Iterable<T>,
  mapper: (item: T, index: number) => TResult | Promise<TResult>,
  options?: SequentialBatchOptions,
): Promise<Array<PromiseSettledResult<TResult>>> {
  const results: Array<PromiseSettledResult<TResult>> = []

  await forEachSequential(
    items,
    async (item, index) => {
      try {
        results.push({
          status: 'fulfilled',
          value: await mapper(item, index),
        })
      } catch (reason) {
        results.push({
          status: 'rejected',
          reason,
        })
      }
    },
    options,
  )

  return results
}
