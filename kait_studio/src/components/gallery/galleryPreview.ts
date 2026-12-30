// Shared asset preview URL projection; no requests or gallery state.
export const GALLERY_RESPONSIVE_PREVIEW_WIDTHS = [640, 960, 1280, 1600, 2048] as const

export const GALLERY_CARD_PREVIEW_SIZES = '(max-width: 519px) calc(50vw - 18px), (max-width: 959px) calc(34vw - 18px), (max-width: 1439px) calc(25vw - 18px), calc(20vw - 18px)'

export function buildGalleryPreviewVariantUrl(src: string | null | undefined, previewWidth: number): string | null {
  if (!src || previewWidth <= 0) return null
  if (src.startsWith('data:') || src.startsWith('blob:')) return null

  try {
    const base = typeof window !== 'undefined' ? window.location.origin : 'http://localhost'
    const url = new URL(src, base)
    const pathname = url.pathname
    let changed = false

    if (pathname.includes('/image-search/assets/') && pathname.endsWith('/thumbnail')) {
      url.searchParams.set('max_edge', String(previewWidth))
      changed = true
    } else if (pathname.includes('/video-search/assets/') && pathname.endsWith('/poster')) {
      url.searchParams.set('max_edge', String(previewWidth))
      changed = true
    } else if (pathname.includes('/audio-search/assets/') && pathname.endsWith('/waveform')) {
      url.searchParams.set('max_width', String(previewWidth))
      url.searchParams.set('height', String(Math.max(96, Math.round(previewWidth / 4))))
      changed = true
    }

    if (!changed) return null
    if (/^[a-z][a-z0-9+.-]*:/i.test(src)) return url.toString()
    return `${url.pathname}${url.search}${url.hash}`
  } catch {
    return null
  }
}

export function buildGalleryPreviewSrcSet(
  src: string | null | undefined,
  widths: readonly number[] = GALLERY_RESPONSIVE_PREVIEW_WIDTHS,
): string | undefined {
  const variants = widths
    .map((width) => {
      const variantUrl = buildGalleryPreviewVariantUrl(src, width)
      return variantUrl ? `${variantUrl} ${width}w` : null
    })
    .filter((variant): variant is string => Boolean(variant))

  return variants.length > 0 ? variants.join(', ') : undefined
}
