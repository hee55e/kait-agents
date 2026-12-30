import type { NativeTranslatorFactory } from './reasoningTranslation'
export const localReasoningTranslator: NativeTranslatorFactory = {
  availability: async () => 'available',
  create: async ({ signal, monitor }) => {
    const worker = new Worker(new URL('./localReasoning.worker.ts', import.meta.url), { type: 'module' })
    const pending = new Map<number, { resolve: (text: string | string[]) => void; reject: (error: Error) => void }>()
    let next = 0
    let progress: ((event: { loaded: number }) => void) | undefined
    monitor({ addEventListener: (_, listener) => { progress = listener } })
    worker.onmessage = (event: MessageEvent<{ id?: number; result?: string | string[]; error?: string; progress?: number }>) => {
      if (event.data.progress !== undefined) { progress?.({ loaded: event.data.progress }); return }
      const id = event.data.id
      if (id === undefined) return
      const request = pending.get(id)
      pending.delete(id)
      if (event.data.error) request?.reject(Error(event.data.error))
      else request?.resolve(event.data.result ?? '')
    }
    const destroy = () => { worker.terminate(); pending.forEach(p => p.reject(Error('Local translation cancelled'))); pending.clear() }
    worker.onerror = event => { pending.forEach(p => p.reject(Error(event.message))); pending.clear() }
    const request = (text?: string | string[]) => new Promise<string | string[]>((resolve, reject) => { const id = ++next; pending.set(id, { resolve, reject }); worker.postMessage({ id, text, modelBase: new URL(`${import.meta.env.BASE_URL}models/`, document.baseURI).href }) })
    signal?.addEventListener('abort', destroy, { once: true })
    try { await request() } catch (error) { destroy(); throw error }
    signal?.removeEventListener('abort', destroy)
    return { translate: async (text, options) => {
      if (options?.signal?.aborted) return text
      const output = await request(text)
      return options?.signal?.aborted ? text : output as string
    }, translateBatch: async (texts, options) => {
      if (options?.signal?.aborted) return texts
      const output = await request(texts)
      return options?.signal?.aborted ? texts : output as string[]
    }, destroy }
  },
}
