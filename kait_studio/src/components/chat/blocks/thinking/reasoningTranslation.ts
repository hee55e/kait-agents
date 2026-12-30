/** Ephemeral display projection only. No API client, history, or model-input dependencies. */
export type Availability = 'unavailable' | 'downloadable' | 'downloading' | 'available'
export type TranslationStatus = Availability | 'initialize' | 'checking' | 'preparing' | 'stalled' | 'ready' | 'error'
interface NativeTranslator {
  translate(text: string, options?: { signal?: AbortSignal }): Promise<string>
  /** Local engine only: independent sequences, not concatenated context. */
  translateBatch?(texts: string[], options?: { signal?: AbortSignal }): Promise<string[]>
  destroy(): void
}
export interface NativeTranslatorFactory {
  availability(options: { sourceLanguage: string; targetLanguage: string }): Promise<Availability>
  create(options: {
    sourceLanguage: string; targetLanguage: string; signal?: AbortSignal
    monitor: (monitor: { addEventListener(type: 'downloadprogress', listener: (event: { loaded: number }) => void): void }) => void
  }): Promise<NativeTranslator>
}
const pair = { sourceLanguage: 'en', targetLanguage: 'ko' }
const isElectron = () => typeof navigator !== 'undefined' && /Electron\//.test(navigator.userAgent)
const localFactory: NativeTranslatorFactory = {
  availability: async () => 'available',
  create: async options => {
    const { localReasoningTranslator } = await import('./localReasoningTranslator')
    return localReasoningTranslator.create(options)
  },
}
const nativeFactory = () => isElectron() ? localFactory : typeof self === 'undefined' ? undefined
  : (self as typeof self & { Translator?: NativeTranslatorFactory }).Translator

// Protect open fences/inline code too: an unfinished code stream is never prose.
const protectedPattern = /```[^]*?(?:```|$)|~~~[^]*?(?:~~~|$)|`+[^`\n]*(?:`+|$)|(?:[A-Za-z]:\\|https?:\/\/|\.{0,2}\/)[^\s<>`]+|\b[\w-]+(?:[\\/.][\w.-]+)+\b|\b(?:\w+_\w+|[a-z]+[A-Z]\w*|[A-Z]{2,}\w*)\b|\b\d+(?:[.,:]\d+)*(?:%|\b)/g
interface ProtectedText { masked: string; values: string[] }
function protect(text: string): ProtectedText {
  const values: string[] = []
  const masked = text.replace(protectedPattern, value => {
    values.push(value)
    return `KAITKEEP${values.length - 1}TOKEN`
  })
  return { masked, values }
}
function restore(text: string, values: string[]): string | null {
  const tokens = text.match(/KAITKEEP\d+TOKEN/g) ?? []
  if (tokens.length !== values.length || values.some((_, i) => tokens.filter(t => t === `KAITKEEP${i}TOKEN`).length !== 1)) return null
  const restored = text.replace(/KAITKEEP(\d+)TOKEN/g, (_, index: string) => values[Number(index)] ?? '')
  return /KAITKEEP/i.test(restored) ? null : restored
}
export interface ReasoningUnit { original: string; eligible: boolean }
export function reasoningUnits(source: string, completed: boolean): ReasoningUnit[] {
  const { masked, values } = protect(source)
  const chunks = masked.match(/[^]*?(?:[.!?](?=\s|$)\s*|\n\s*\n)|[^]+$/g) ?? []
  return chunks.map((chunk, index) => {
    const original = chunk.replace(/KAITKEEP(\d+)TOKEN/g, (_, i: string) => values[Number(i)])
    const prose = chunk.replace(/KAITKEEP\d+TOKEN/g, '')
    return { original, eligible: (completed || index < chunks.length - 1 || /(?:[.!?]\s*|\n\s*\n)$/.test(chunk))
      && /[a-zA-Z]{2}/.test(prose) && !/[가-힣]/.test(prose) && original.length <= 4000 }
  })
}

export class ReasoningTranslator {
  private state: { status: TranslationStatus; progress?: number } = { status: 'initialize' }
  private listeners = new Set<() => void>()
  private translator?: NativeTranslator
  private initializing?: Promise<void>
  private checking?: Promise<void>
  private chain: Promise<unknown> = Promise.resolve()
  private batchQueue: { text: string; signal: AbortSignal; resolve: (s: string) => void; reject: (e: unknown) => void }[] = []
  private batching = false
  private cache = new Map<string, string>()
  private pending = new Map<string, { promise: Promise<string>; signals: Set<AbortSignal> }>()
  constructor(private factory: () => NativeTranslatorFactory | undefined = nativeFactory) {}
  snapshot = () => this.state
  subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener) } }
  get isLocal() { return this.factory === nativeFactory && isElectron() }
  get isReady() { return Boolean(this.translator) }
  get cacheSize() { return this.cache.size }
  private publish(status: TranslationStatus, progress?: number) {
    if (this.state.status === status && this.state.progress === progress) return
    this.state = { status, progress }; this.listeners.forEach(listener => listener())
  }
  check(): Promise<void> {
    if (this.translator || this.initializing || this.state.status === 'stalled' || this.state.status === 'error') return Promise.resolve()
    if (this.checking) return this.checking
    const api = this.factory()
    if (!api) { this.publish('unavailable'); return Promise.resolve() }
    this.publish('checking')
    this.checking = this.bounded(api.availability(pair), 5000).then(status => {
      if (!this.initializing && !this.translator) this.publish(status)
    }).catch(() => { if (!this.initializing && !this.translator) this.publish('error') })
      .finally(() => { this.checking = undefined })
    return this.checking
  }
  /** Must be invoked directly by an explicit user click, never a mount/preference effect. */
  initialize(): Promise<void> {
    if (this.translator) return Promise.resolve()
    if (this.initializing) return this.initializing
    const api = this.factory()
    if (!api) { this.publish('unavailable'); return Promise.resolve() }
    const controller = new AbortController()
    // create() being pending is not evidence that the browser is downloading.
    this.publish('preparing')
    let lastProgress = 0
    let stallTimer: ReturnType<typeof setTimeout>
    let rejectStalled!: (error: Error) => void
    const stalled = new Promise<never>((_, reject) => { rejectStalled = reject })
    const failStalled = () => { controller.abort(); rejectStalled(Error('Native initialization stalled')) }
    const armStall = () => { clearTimeout(stallTimer); stallTimer = setTimeout(failStalled, this.factory === nativeFactory && isElectron() ? 120000 : 15000) }
    armStall()
    const totalTimer = setTimeout(failStalled, 120000)
    const cleanup = () => { clearTimeout(stallTimer); clearTimeout(totalTimer) }
    try {
      const creation = api.create({ ...pair, signal: controller.signal, monitor: monitor => {
        monitor.addEventListener('downloadprogress', event => {
          if (controller.signal.aborted || !Number.isFinite(event.loaded) || event.loaded < 0 || event.loaded > 1) return
          if (event.loaded > lastProgress) { lastProgress = event.loaded; armStall() }
          this.publish('downloading', lastProgress)
        })
      } })
      // Late native completion after timeout is discarded, not silently installed.
      void creation.then(translator => { if (controller.signal.aborted) translator.destroy() }, () => undefined)
      this.initializing = Promise.race([creation, stalled]).then(translator => {
        this.translator = translator; this.publish('ready')
      }).catch(() => {
        const timedOut = controller.signal.aborted
        controller.abort()
        this.publish(timedOut ? 'stalled' : 'error')
      }).finally(() => { cleanup(); this.initializing = undefined })
    } catch { cleanup(); controller.abort(); this.publish('error'); return Promise.resolve() }
    return this.initializing
  }
  private bounded<T>(promise: Promise<T>, ms: number): Promise<T> {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error('Native translation timeout')), ms)
      promise.then(value => { clearTimeout(timer); resolve(value) }, error => { clearTimeout(timer); reject(error) })
    })
  }
  private enqueueBatch(text: string, signal: AbortSignal): Promise<string> {
    const promise = new Promise<string>((resolve, reject) => { this.batchQueue.push({ text, signal, resolve, reject }) })
    if (!this.batching) { this.batching = true; void this.drainBatches() }
    return promise
  }
  private async drainBatches() {
    // Idle first sentence starts immediately. Backlog coalesces while it is computing.
    let first = true
    while (this.batchQueue.length) {
      const cancelled = this.batchQueue.filter(item => item.signal.aborted)
      this.batchQueue = this.batchQueue.filter(item => !item.signal.aborted)
      cancelled.forEach(item => item.resolve(item.text))
      const items = this.batchQueue.splice(0, first ? 1 : 4)
      first = false
      if (!items.length) break
      try {
        const outputs = await this.bounded(this.translator!.translateBatch!(items.map(item => item.text)), 15000)
        if (outputs.length !== items.length) throw Error('Invalid local batch mapping')
        items.forEach((item, i) => item.resolve(outputs[i]))
      } catch (error) { items.forEach(item => item.reject(error)) }
    }
    this.batching = false
  }
  translate(original: string, signal: AbortSignal): Promise<string> {
    const { masked, values } = protect(original)
    if (!this.translator || signal.aborted || original.length > 4000 || /[가-힣]/.test(masked) || !/[a-zA-Z]{2}/.test(masked.replace(/KAITKEEP\d+TOKEN/g, '')) || /KAITKEEP/i.test(original)) return Promise.resolve(original)
    const cached = this.cache.get(original)
    if (cached !== undefined) { this.cache.delete(original); this.cache.set(original, cached); return Promise.resolve(cached) }
    const existing = this.pending.get(original)
    if (existing) { existing.signals.add(signal); return existing.promise.then(value => signal.aborted ? original : value) }
    if (this.pending.size >= 64) return Promise.resolve(original)
    const signals = new Set([signal])
    const promise = (this.translator.translateBatch ? Promise.resolve() : this.chain).then(async () => {
      if ([...signals].every(s => s.aborted) || !this.translator) return original
      const controller = new AbortController()
      const cancel = () => { if ([...signals].every(s => s.aborted)) controller.abort() }
      signals.forEach(s => s.addEventListener('abort', cancel, { once: true }))
      try {
        // Queue wait is not inference time: apply the local deadline only after dispatch.
        const translated = await (this.translator.translateBatch ? this.enqueueBatch(masked, controller.signal)
          : this.bounded(this.translator.translate(masked, { signal: controller.signal }), 15000))
        if (controller.signal.aborted) return original
        const restored = restore(translated, values)
        if (!restored?.trim() || restored.length > 12000) { this.publish('error'); return original }
        const display = (original.match(/^\s*/)?.[0] ?? '') + restored.trim() + (original.match(/\s*$/)?.[0] ?? '')
        this.cache.set(original, display)
        // 256 entries, at most ~1 MiB of source text (individual units <= 4 KiB).
        while (this.cache.size > 256) this.cache.delete(this.cache.keys().next().value!)
        return display
      } catch { if (!controller.signal.aborted) this.publish('error'); return original }
      finally { controller.abort(); signals.forEach(s => s.removeEventListener('abort', cancel)) }
    }).finally(() => { this.pending.delete(original) })
    this.pending.set(original, { promise, signals })
    this.chain = promise.catch(() => undefined)
    return promise.then(value => signal.aborted ? original : value)
  }
}
export const reasoningTranslator = new ReasoningTranslator()
