export interface ParsedDataUrl {
  mimeType: string
  base64Data: string
}

export function parseDataUrl(dataUrl: string): ParsedDataUrl {
  const normalized = String(dataUrl || '').trim()
  const commaIndex = normalized.indexOf(',')
  if (commaIndex < 0) {
    throw new Error('Invalid data URL')
  }

  const metadata = normalized.slice(0, commaIndex)
  const base64Data = normalized.slice(commaIndex + 1)
  const mimeMatch = metadata.match(/^data:([^;]+);base64$/)
  const mimeType = mimeMatch?.[1] || 'application/octet-stream'

  if (!base64Data) {
    throw new Error('Empty base64 payload')
  }

  return { mimeType, base64Data }
}

export function dataUrlToBlob(dataUrl: string): Blob {
  const parsed = parseDataUrl(dataUrl)
  const binary = atob(parsed.base64Data)
  const bytes = new Uint8Array(binary.length)

  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }

  return new Blob([bytes], { type: parsed.mimeType })
}

export function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onloadend = () => resolve(reader.result as string)
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(blob)
  })
}
