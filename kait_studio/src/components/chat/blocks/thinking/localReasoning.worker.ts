import type { localReasoningTranslator } from './localReasoningEngine'
let translator: Awaited<ReturnType<typeof localReasoningTranslator.create>> | undefined
let queue: Promise<void> = Promise.resolve()
self.onmessage = (event: MessageEvent<{ id: number; text?: string | string[]; modelBase: string }>) => {
  queue = queue.then(async () => {
  const { id, text } = event.data
  try {
    const { localReasoningTranslator, configureLocalModelBase } = await import('./localReasoningEngine')
    configureLocalModelBase(event.data.modelBase)
    if (!translator) translator = await localReasoningTranslator.create({ sourceLanguage: 'en', targetLanguage: 'ko', monitor: m => m.addEventListener('downloadprogress', e => self.postMessage({ progress: e.loaded })) })
    const result = text === undefined ? '' : Array.isArray(text) ? await translator.translateBatch!(text) : await translator.translate(text)
    self.postMessage({ id, result })
  } catch (error) { self.postMessage({ id, error: String(error) }) }
  })
}
