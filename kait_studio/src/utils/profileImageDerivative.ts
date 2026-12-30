import { canonicalizeAssetPath, resolveMediaUrlForRender } from './mediaUrl'

/**
 * Display-size derivatives for public profile images.
 *
 * Profile/identity uploads are stored at full upload resolution (commonly
 * 1254x1254). Painting one of those into a 24-78px avatar or card makes the
 * browser downscale in a single pass and stair-step visibly. Serving a source
 * that is already near the display size removes that aliasing; CSS
 * `image-rendering` has no effect on it.
 *
 * The backend generates and caches these on demand at
 * `/api/v1/assets/image-derivative/{family}/{filename}?max_edge=N`.
 */

const PROFILE_IMAGE_FAMILIES = new Set(['profiles', 'identity'])
const RASTER_PROFILE_EXTENSION_PATTERN = /\.(?:png|jpe?g|webp)$/i
const CANONICAL_ASSETS_PREFIX = '/api/v1/assets/images/'
const LEGACY_ASSETS_PREFIX = '/assets/images/'

/** Must stay in sync with `PROFILE_DERIVATIVE_EDGE_BUCKETS` on the backend. */
export const PROFILE_DERIVATIVE_EDGE_BUCKETS = Object.freeze([
  24, 32, 48, 64, 96, 128, 160, 192, 256, 384, 512,
])

export interface ProfileImageDerivativeSources {
  src: string
  srcSet: string
  sizes: string
}

/** Round a needed pixel edge up to the nearest cached bucket. */
export function bucketProfileDerivativeEdge(value: number): number {
  const edge = Number.isFinite(value) ? Math.max(1, Math.round(value)) : 160
  for (const bucket of PROFILE_DERIVATIVE_EDGE_BUCKETS) {
    if (bucket >= edge) return bucket
  }
  return PROFILE_DERIVATIVE_EDGE_BUCKETS[PROFILE_DERIVATIVE_EDGE_BUCKETS.length - 1]
}

function parseProfileImageTarget(value: unknown): { family: string; filename: string } | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  // Inline payloads and object URLs are not part of the public namespace.
  if (!trimmed || trimmed.startsWith('data:') || trimmed.startsWith('blob:')) return null

  let canonical = canonicalizeAssetPath(trimmed)
  if (!canonical.startsWith('/')) {
    // A non-loopback absolute URL still names the same asset; keep its path.
    try {
      canonical = new URL(canonical).pathname
    } catch {
      return null
    }
  }

  const path = canonical.split('?')[0].split('#')[0]
  const prefix = path.startsWith(CANONICAL_ASSETS_PREFIX)
    ? CANONICAL_ASSETS_PREFIX
    : path.startsWith(LEGACY_ASSETS_PREFIX)
      ? LEGACY_ASSETS_PREFIX
      : null
  if (!prefix) return null

  const [family, filename, ...rest] = path.slice(prefix.length).split('/')
  if (rest.length || !family || !filename) return null
  if (!PROFILE_IMAGE_FAMILIES.has(family)) return null
  if (!RASTER_PROFILE_EXTENSION_PATTERN.test(filename)) return null
  return { family, filename }
}

export function buildProfileImageDerivativeUrl(value: unknown, maxEdge: number): string | null {
  const target = parseProfileImageTarget(value)
  if (!target) return null
  const edge = bucketProfileDerivativeEdge(maxEdge)
  return resolveMediaUrlForRender(
    `/api/v1/assets/image-derivative/${target.family}/${target.filename}?max_edge=${edge}`,
  )
}

/**
 * Build `src`/`srcSet`/`sizes` for an element whose rendered box is
 * `displayEdge` CSS px tall (the cover-cropped dimension for square sources).
 *
 * `sizes` carries the layout width so the browser picks the smallest source
 * that still satisfies the device pixel ratio: display size at 1x, double at 2x.
 */
export function buildProfileImageDerivativeSources(
  value: unknown,
  displayEdge: number,
): ProfileImageDerivativeSources | null {
  const base = parseProfileImageTarget(value)
  if (!base) return null

  const edge = Math.max(1, Math.round(displayEdge))
  const candidates = [edge, edge * 2].map(bucketProfileDerivativeEdge)
  const unique = Array.from(new Set(candidates))

  const srcSet = unique
    .map((candidate) => {
      const url = buildProfileImageDerivativeUrl(value, candidate)
      return url ? `${url} ${candidate}w` : null
    })
    .filter((entry): entry is string => entry !== null)
  if (!srcSet.length) return null

  const src = buildProfileImageDerivativeUrl(value, unique[0])
  if (!src) return null

  return { src, srcSet: srcSet.join(', '), sizes: `${edge}px` }
}
