import { DEFAULT_LOCALE, resolveLocale, translate, useLocaleStore, type Locale } from '../../../locales'

const BYTES_IN_MB = 1024 * 1024

export const PROFILE_IMAGE_RULES = Object.freeze({
  MAX_FILE_BYTES: 10 * BYTES_IN_MB,
  MAX_DIMENSION: 512,
  QUALITY: 0.85,
  MAX_DATA_URL_CHARS: 2_000_000,
  MAX_PREVIEW_DATA_URL_CHARS: 2_000_000,
  MAX_MANUAL_URL_CHARS: 4096,
  ALLOWED_FILE_TYPES: ['image/jpeg', 'image/png', 'image/webp', 'image/gif'],
})

const ALLOWED_FILE_TYPES_SET = new Set<string>(PROFILE_IMAGE_RULES.ALLOWED_FILE_TYPES)

const getActiveLocale = (): Locale => {
  try {
    return resolveLocale(useLocaleStore.getState().locale, DEFAULT_LOCALE)
  } catch {
    return DEFAULT_LOCALE
  }
}

const t = (key: any, params?: Record<string, string | number>): string =>
  translate(key, getActiveLocale(), params)

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(file)
  })
}

function loadImageFromFile(file: File): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const objectUrl = URL.createObjectURL(file)
    const image = new Image()

    image.onload = () => {
      URL.revokeObjectURL(objectUrl)
      resolve(image)
    }
    image.onerror = () => {
      URL.revokeObjectURL(objectUrl)
      reject(new Error(t('dashboard.profile.errors.decodeFailed')))
    }

    image.src = objectUrl
  })
}

export function isDataImageUrl(value: string): boolean {
  return /^data:image\/[a-z0-9.+-]+;base64,/i.test(value)
}

export function estimateDataUrlBytes(dataUrl: string): number {
  if (!isDataImageUrl(dataUrl)) return 0
  const commaIndex = dataUrl.indexOf(',')
  if (commaIndex < 0) return 0
  const payloadLength = Math.max(0, dataUrl.length - commaIndex - 1)
  return Math.floor((payloadLength * 3) / 4)
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function shouldRenderProfileImagePreview(value: string): boolean {
  if (!value) return false
  if (!isDataImageUrl(value)) return true
  return value.length <= PROFILE_IMAGE_RULES.MAX_PREVIEW_DATA_URL_CHARS
}

export function getProfileImageInputValue(value: string): string {
  return isDataImageUrl(value) ? '' : value
}

export function getProfileImageInputPlaceholder(value: string): string {
  if (!isDataImageUrl(value)) {
    return t('dashboard.profile.placeholders.imageUrl')
  }
  return t('dashboard.profile.placeholders.embeddedImageData', {
    size: formatBytes(estimateDataUrlBytes(value)),
  })
}

export function validateProfileImageForSave(value: string): string | null {
  if (!value) return null
  if (!isDataImageUrl(value)) return null
  if (value.length <= PROFILE_IMAGE_RULES.MAX_DATA_URL_CHARS) return null
  return t('dashboard.profile.errors.embeddedPayloadTooLarge')
}

async function resizeImageFile(file: File): Promise<string> {
  if (file.type === 'image/gif') {
    // Preserve animated GIF by keeping original binary payload.
    return readFileAsDataUrl(file)
  }

  const image = await loadImageFromFile(file)
  let { width, height } = image

  if (width <= PROFILE_IMAGE_RULES.MAX_DIMENSION && height <= PROFILE_IMAGE_RULES.MAX_DIMENSION) {
    return readFileAsDataUrl(file)
  }

  if (width >= height) {
    height = Math.round((height * PROFILE_IMAGE_RULES.MAX_DIMENSION) / width)
    width = PROFILE_IMAGE_RULES.MAX_DIMENSION
  } else {
    width = Math.round((width * PROFILE_IMAGE_RULES.MAX_DIMENSION) / height)
    height = PROFILE_IMAGE_RULES.MAX_DIMENSION
  }

  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height

  const context = canvas.getContext('2d')
  if (!context) {
    throw new Error(t('dashboard.profile.errors.canvasInitFailed'))
  }
  context.drawImage(image, 0, 0, width, height)

  const outputType = file.type === 'image/png' ? 'image/png' : 'image/jpeg'
  return canvas.toDataURL(outputType, PROFILE_IMAGE_RULES.QUALITY)
}

export async function toOptimizedProfileImageDataUrl(file: File): Promise<string> {
  if (!ALLOWED_FILE_TYPES_SET.has(file.type)) {
    throw new Error(t('dashboard.profile.errors.invalidImageType'))
  }
  if (file.size > PROFILE_IMAGE_RULES.MAX_FILE_BYTES) {
    throw new Error(t('dashboard.profile.errors.imageTooLarge'))
  }

  const optimizedDataUrl = await resizeImageFile(file)
  const validationError = validateProfileImageForSave(optimizedDataUrl)
  if (validationError) {
    throw new Error(validationError)
  }
  return optimizedDataUrl
}
