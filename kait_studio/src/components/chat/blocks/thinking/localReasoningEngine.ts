import { env, pipeline, AutoTokenizer } from '@huggingface/transformers'
import type { NativeTranslatorFactory } from './reasoningTranslation'

let modelBase = '/models/'
export function configureLocalModelBase(base: string) {
  const url = new URL(base)
  if (url.origin !== self.location.origin) throw Error('Local model must be same-origin')
  modelBase = url.href
}
/** Model files are same-origin build assets, never a remote inference endpoint. */
export const localReasoningTranslator: NativeTranslatorFactory = {
  availability: async () => 'available',
  create: async ({ signal, monitor }) => {
    env.allowLocalModels = true
    env.allowRemoteModels = false
    env.localModelPath = modelBase
    if (env.backends.onnx.wasm) {
      env.backends.onnx.wasm.numThreads = 1
      env.backends.onnx.wasm.wasmPaths = new URL('reasoning-runtime/', new URL(modelBase, self.location.origin)).href
    }
    let progress: ((event: { loaded: number }) => void) | undefined
    monitor({ addEventListener: (_, listener) => { progress = listener } })
    const translator = await pipeline('translation', 'reasoning-en-ko', {
      dtype: 'q8', device: 'wasm', local_files_only: true,
      progress_callback: event => {
        if ('progress' in event && Number.isFinite(event.progress)) progress?.({ loaded: event.progress / 100 })
      },
    })
    if (signal?.aborted) { await translator.dispose(); throw new DOMException('Cancelled', 'AbortError') }
    // OPUS en-ko has separate sentencepiece input and target vocabulary IDs.
    // The public conversion's tokenizer.json uses target IDs for input: never use it for encoding.
    const source = await AutoTokenizer.from_pretrained('reasoning-en-ko/source', { local_files_only: true })
    source.batch_decode = translator.tokenizer.batch_decode.bind(translator.tokenizer)
    source.decode = translator.tokenizer.decode.bind(translator.tokenizer)
    translator.tokenizer = source
    const translateBatch = async (texts: string[], options?: { signal?: AbortSignal }) => {
      const parts = texts.map(text => text.split(/(KAITKEEP\d+TOKEN)/g))
      const jobs: { row: number; col: number; text: string }[] = []
      parts.forEach((row, r) => row.forEach((part, c) => {
        if (!/^KAITKEEP\d+TOKEN$/.test(part) && /[A-Za-z]{2}/.test(part)) jobs.push({ row: r, col: c, text: part })
      }))
      // Actual independent model batch. Cap both rows and input tokens, never truncate or concatenate.
      for (let offset = 0; offset < jobs.length;) {
        if (options?.signal?.aborted) throw new DOMException('Cancelled', 'AbortError')
        const group: typeof jobs = []
        let tokens = 0
        while (offset < jobs.length && group.length < 4) {
          const job = jobs[offset]
          const count = source.encode(job.text.trim()).length
          if (count > 480) throw Error('Local translation input exceeds safe model context')
          if (group.length && tokens + count > 512) break
          tokens += count; group.push(job); offset++
        }
        const output = await translator(group.map(job => job.text.trim()), { max_new_tokens: 256, num_beams: 1 } as Parameters<typeof translator>[1])
        const rows = Array.isArray(output) ? output : [output]
        if (rows.length !== group.length) throw Error('Local translation batch shape mismatch')
        group.forEach((job, i) => {
          const value = rows[i] && 'translation_text' in rows[i] ? rows[i].translation_text : undefined
          if (typeof value !== 'string' || !value.trim()) throw Error('Local translation returned no text')
          parts[job.row][job.col] = (job.text.match(/^\s*/)?.[0] ?? '') + value.trim() + (job.text.match(/\s*$/)?.[0] ?? '')
        })
      }
      return parts.map(row => row.join(''))
    }
    return {
      translateBatch,
      translate: async (text, options) => { return (await translateBatch([text], options))[0] },
      destroy: () => { void translator.dispose() },
    }
  },
}
