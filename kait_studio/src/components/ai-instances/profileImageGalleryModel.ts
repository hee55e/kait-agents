import { sanitizeProfileImageUrl, sanitizeProfileImageUrls } from '../../utils/profileImageGuard'

export const PROFILE_IMAGE_GALLERY_MAX = 5

export interface ProfileImageGalleryState {
  primaryUrl: string | null
  urls: string[]
  previewIndex: number
}

export type ProfileImageDeleteResult =
  | { ok: true; state: ProfileImageGalleryState }
  | { ok: false; reason: 'primary_requires_replacement'; state: ProfileImageGalleryState }

export function createProfileImageGalleryState(
  primaryValue: unknown,
  galleryValue: unknown,
  previewIndex = 0,
): ProfileImageGalleryState {
  const primaryUrl = sanitizeProfileImageUrl(primaryValue)
  const hasCanonicalGallery = Array.isArray(galleryValue)
  const urls = sanitizeProfileImageUrls(galleryValue, PROFILE_IMAGE_GALLERY_MAX)
  if (!hasCanonicalGallery && urls.length === 0 && primaryUrl) urls.push(primaryUrl)
  return {
    primaryUrl,
    urls,
    previewIndex: clampProfileImagePreviewIndex(previewIndex, urls.length),
  }
}

export function clampProfileImagePreviewIndex(index: number, length: number): number {
  if (length <= 0) return 0
  return Math.min(Math.max(0, Math.trunc(index)), length - 1)
}

export function moveProfileImagePreview(
  state: ProfileImageGalleryState,
  direction: -1 | 1,
): ProfileImageGalleryState {
  if (state.urls.length <= 1) return state
  const previewIndex = (state.previewIndex + direction + state.urls.length) % state.urls.length
  return { ...state, previewIndex }
}

export function addProfileImage(
  state: ProfileImageGalleryState,
  value: unknown,
): ProfileImageGalleryState {
  const url = sanitizeProfileImageUrl(value)
  if (!url || state.urls.includes(url) || state.urls.length >= PROFILE_IMAGE_GALLERY_MAX) return state
  const urls = [...state.urls, url]
  return {
    primaryUrl: state.primaryUrl ?? url,
    urls,
    previewIndex: urls.length - 1,
  }
}

export function replaceProfileImage(
  state: ProfileImageGalleryState,
  value: unknown,
): ProfileImageGalleryState {
  const url = sanitizeProfileImageUrl(value)
  const currentUrl = state.urls[state.previewIndex]
  if (!url || !currentUrl) return state

  const duplicateIndex = state.urls.indexOf(url)
  if (duplicateIndex >= 0 && duplicateIndex !== state.previewIndex) return state

  const urls = [...state.urls]
  urls[state.previewIndex] = url
  return {
    primaryUrl: state.primaryUrl === currentUrl ? url : state.primaryUrl,
    urls,
    previewIndex: state.previewIndex,
  }
}

export function setPreviewedProfileImageAsPrimary(
  state: ProfileImageGalleryState,
): ProfileImageGalleryState {
  const primaryUrl = state.urls[state.previewIndex]
  return primaryUrl ? { ...state, primaryUrl } : state
}

export function deletePreviewedProfileImage(
  state: ProfileImageGalleryState,
): ProfileImageDeleteResult {
  const currentUrl = state.urls[state.previewIndex]
  if (!currentUrl) return { ok: true, state }
  if (currentUrl === state.primaryUrl && state.urls.length > 1) {
    return { ok: false, reason: 'primary_requires_replacement', state }
  }

  const urls = state.urls.filter((_, index) => index !== state.previewIndex)
  return {
    ok: true,
    state: {
      primaryUrl: currentUrl === state.primaryUrl ? null : state.primaryUrl,
      urls,
      previewIndex: clampProfileImagePreviewIndex(state.previewIndex, urls.length),
    },
  }
}
