import { useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import { useTranslation } from '../../locales'
import { sanitizeProfileImageUrl } from '../../utils/profileImageGuard'
import {
  addProfileImage,
  createProfileImageGalleryState,
  deletePreviewedProfileImage,
  PROFILE_IMAGE_GALLERY_MAX,
  replaceProfileImage,
  setPreviewedProfileImageAsPrimary,
  type ProfileImageGalleryState,
} from '../ai-instances/profileImageGalleryModel'

interface AccountProfileImages {
  profile_image_url?: unknown
  profile_image_urls?: unknown
}

export interface AccountProfileImageUpdate {
  profile_image_url: string | null
  profile_image_urls: string[]
}

const ACCEPTED_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/gif']

function readGallery(user: AccountProfileImages | null): ProfileImageGalleryState {
  const state = createProfileImageGalleryState(user?.profile_image_url, user?.profile_image_urls)
  return { ...state, previewIndex: Math.max(0, state.urls.indexOf(state.primaryUrl ?? '')) }
}

function sameImages(a: ProfileImageGalleryState, b: ProfileImageGalleryState): boolean {
  return a.primaryUrl === b.primaryUrl && a.urls.length === b.urls.length
    && a.urls.every((url, index) => url === b.urls[index])
}

export function confirmsAccountProfileImages(user: AccountProfileImages, update: AccountProfileImageUpdate) {
  return Array.isArray(user.profile_image_urls)
    && sameImages(readGallery(user), readGallery(update))
}

export function useAccountProfileImages(
  user: Record<string, unknown> | null,
  upload: (file: File) => Promise<string>,
) {
  const { t } = useTranslation()
  const baseline = useMemo(() => readGallery({
    profile_image_url: user?.profile_image_url,
    profile_image_urls: user?.profile_image_urls,
  }), [user])
  const [draft, setDraft] = useState(() => ({ baseline, gallery: baseline }))
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const mode = useRef<'add' | 'replace'>('add')
  const pendingUpload = useRef<AbortController | null>(null)
  const gallery = draft.baseline === baseline ? draft.gallery : baseline

  useEffect(() => {
    setUploading(false)
    setError(null)
    // Cancel applying an old upload result if the current user changes or we unmount.
    return () => {
      pendingUpload.current?.abort()
      pendingUpload.current = null
    }
  }, [baseline])

  function updateGallery(next: ProfileImageGalleryState) {
    setDraft({ baseline, gallery: next })
    setError(null)
  }

  function openPicker(nextMode: 'add' | 'replace') {
    mode.current = nextMode
    fileRef.current?.click()
  }

  async function onFileSelect(event: ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0]
    event.currentTarget.value = ''
    const action = mode.current
    if (!file || pendingUpload.current) return
    if (action === 'add' && gallery.urls.length >= PROFILE_IMAGE_GALLERY_MAX) return
    if (!ACCEPTED_TYPES.includes(file.type)) {
      setError(t('userSettings.messages.imageTypeUnsupported'))
      return
    }
    if (file.size > 10 * 1024 * 1024) {
      setError(t('userSettings.messages.imageSizeExceeded'))
      return
    }

    const request = new AbortController()
    pendingUpload.current = request
    setUploading(true)
    setError(null)
    try {
      const url = sanitizeProfileImageUrl(await upload(file))
      if (request.signal.aborted) return
      if (!url) throw new Error('Invalid uploaded image URL')
      updateGallery(action === 'replace' ? replaceProfileImage(gallery, url) : addProfileImage(gallery, url))
    } catch {
      if (!request.signal.aborted) setError(t('userSettings.messages.imageProcessingFailed'))
    } finally {
      if (!request.signal.aborted) {
        pendingUpload.current = null
        setUploading(false)
      }
    }
  }

  const imageUpdate: AccountProfileImageUpdate | undefined = sameImages(gallery, baseline) ? undefined : {
    profile_image_url: gallery.primaryUrl,
    profile_image_urls: gallery.urls,
  }

  return {
    gallery, imageUpdate, uploading, error, fileRef, onFileSelect,
    accept: ACCEPTED_TYPES.join(','),
    onAdd: () => openPicker('add'),
    onReplace: () => openPicker('replace'),
    onSelect: (index: number) => updateGallery({ ...gallery, previewIndex: index }),
    onReset: () => updateGallery(baseline),
    onSetPrimary: () => updateGallery(setPreviewedProfileImageAsPrimary(gallery)),
    onDelete: () => {
      const result = deletePreviewedProfileImage(gallery)
      if (result.ok) updateGallery(result.state)
      else setError(t('userSettings.profile.gallery.primaryDeleteBlocked'))
    },
  }
}

export type AccountProfileImageEditor = ReturnType<typeof useAccountProfileImages>
