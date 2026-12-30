import { fileToBase64 } from '../../../chat/utils/messageHelpers'

import { TEXT_PREVIEW_CHAR_LIMIT } from './constants'
import { asString, inferMediaType } from './utils'
import { isOfficePreviewFile } from './officePreview'

export interface PreparedPreviewSelectionState {
  nextState: Record<string, unknown>
  objectUrl: string | null
}

export async function preparePreviewSelectionState(
  selectedFile: File & { path?: string },
): Promise<PreparedPreviewSelectionState> {
  const selectedPath = asString(selectedFile.path)
  const selectedMediaType = inferMediaType({
    explicitType: null,
    mimeType: selectedFile.type || null,
    fileName: selectedFile.name,
  })

  const nextState: Record<string, unknown> = {
    file_size: selectedFile.size,
    mime_type: selectedFile.type || undefined,
    media_type: selectedMediaType,
    base64: undefined,
    data_url: undefined,
    url: undefined,
    markdown_content: undefined,
    text_content: undefined,
    subscription_mode: 'off',
    filePath: selectedPath || selectedFile.name,
    file_path: selectedPath || selectedFile.name,
  }

  if (selectedMediaType === 'image') {
    try {
      nextState.base64 = await fileToBase64(selectedFile)
    } catch {
      // Fall back to an object URL below when local encoding is not available.
    }
  }

  if (!selectedPath && !nextState.base64) {
    nextState.url = URL.createObjectURL(selectedFile)
  }

  if (
    (selectedMediaType === 'markdown' || selectedMediaType === 'text' || selectedMediaType === 'document')
    && !isOfficePreviewFile(selectedFile.name)
  ) {
    try {
      const textContent = await selectedFile.slice(0, TEXT_PREVIEW_CHAR_LIMIT).text()
      if (selectedMediaType === 'markdown') {
        nextState.markdown_content = textContent
      } else {
        nextState.text_content = textContent
      }
    } catch {
      // Ignore text preview extraction failures. Renderer falls back safely.
    }
  }

  return {
    nextState,
    objectUrl: asString(nextState.url),
  }
}
