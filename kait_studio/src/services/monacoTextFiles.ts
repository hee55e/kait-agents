import type { createModelReference } from '@codingame/monaco-vscode-api/monaco'

import { readEditorMode } from './editorMode'
import { toMonacoFileUri } from '../utils/monacoFileUri'

export type MonacoTextFileReference = Awaited<ReturnType<typeof createModelReference>>
type MonacoTextResource = Parameters<typeof createModelReference>[0]

type MonacoTextApi = {
  URI: {
    parse: (value: string) => MonacoTextResource
  }
  createModelReference: typeof createModelReference
}

let monacoTextApiPromise: Promise<MonacoTextApi> | null = null

export function shouldUseMonacoVscodeTextModels(): boolean {
  return readEditorMode() === 'vscode'
}

async function getMonacoTextApi(): Promise<MonacoTextApi> {
  if (monacoTextApiPromise) return monacoTextApiPromise
  if (!shouldUseMonacoVscodeTextModels()) {
    throw new Error('Monaco VSCode text models are disabled in stable editor mode')
  }

  monacoTextApiPromise = (async () => {
    const [
      bootstrapModule,
      monacoModule,
      uriModule,
    ] = await Promise.all([
      import('../bootstrap/monacoVscode'),
      import('@codingame/monaco-vscode-api/monaco'),
      import('@codingame/monaco-vscode-api/vscode/vs/base/common/uri'),
    ])

    await bootstrapModule.initializeMonacoVscode()

    return {
      URI: uriModule.URI,
      createModelReference: monacoModule.createModelReference,
    }
  })().catch((error) => {
    monacoTextApiPromise = null
    throw error
  })

  return monacoTextApiPromise
}

export async function openMonacoTextFile(
  filePath: string,
  initialContent?: string
): Promise<MonacoTextFileReference> {
  const { URI, createModelReference } = await getMonacoTextApi()
  return createModelReference(URI.parse(toMonacoFileUri(filePath)), initialContent)
}
