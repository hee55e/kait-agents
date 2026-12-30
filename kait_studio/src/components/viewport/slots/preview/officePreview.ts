import { DOCUMENT_EXTENSIONS, DOCUMENT_MIME_TYPES } from './constants'
import { getFileExtension, getFileNameFromPath } from './utils'

export const OFFICE_PREVIEW_EXTENSIONS = DOCUMENT_EXTENSIONS
export const OFFICE_PREVIEW_MIME_TYPES = DOCUMENT_MIME_TYPES

export function isOfficePreviewFile(pathOrName: string | null): boolean {
  const extension = getFileExtension(getFileNameFromPath(pathOrName) || pathOrName)
  return Boolean(extension && OFFICE_PREVIEW_EXTENSIONS.has(extension))
}

export function isOfficePreviewMimeType(mimeType: string | null): boolean {
  const normalizedMimeType = mimeType?.toLowerCase() || ''
  return OFFICE_PREVIEW_MIME_TYPES.has(normalizedMimeType)
}

export function formatOfficePreviewKind(fileName: string | null): string {
  const extension = getFileExtension(fileName)
  switch (extension) {
    case 'doc':
    case 'docx':
    case 'docm':
    case 'dot':
    case 'dotx':
    case 'dotm':
    case 'odt':
    case 'ott':
    case 'rtf':
      return 'document'
    case 'xls':
    case 'xlsx':
    case 'xlsm':
    case 'xlsb':
    case 'xlt':
    case 'xltx':
    case 'xltm':
    case 'ods':
    case 'ots':
      return 'spreadsheet'
    case 'ppt':
    case 'pptx':
    case 'pptm':
    case 'pps':
    case 'ppsx':
    case 'ppsm':
    case 'pot':
    case 'potx':
    case 'potm':
    case 'odp':
    case 'otp':
      return 'presentation'
    case 'hwp':
    case 'hwpx':
      return 'Hangul document'
    default:
      return 'office document'
  }
}
