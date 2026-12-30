import { memo, useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import { createPortal } from 'react-dom'
import { Bot, Loader2, Pencil, Save, Trash2, X } from 'lucide-react'
import { shallow } from 'zustand/shallow'

import apiClient from '../../../api/client'
import {
  INTELLIGENCE_CATEGORY,
  formatCompactIntelligenceCategoryLabel,
  normalizeIntelligenceCategoryPath,
} from '../../../api/intelligenceTaxonomy.contract'
import type { AIInstance } from '../../../api/aiCore.contract'
import useTranslation from '../../../locales'
import useStore from '../../../stores/useStore'
import { ConfirmModal, useConfirm } from '../../ui'
import { AIIdentityAvatar } from '../../ui/AIIdentityAvatar'

import ProfileImageGallery from '../../ai-instances/ProfileImageGallery'
import {
  addProfileImage,
  createProfileImageGalleryState,
  deletePreviewedProfileImage,
  moveProfileImagePreview,
  replaceProfileImage,
  setPreviewedProfileImageAsPrimary,
  type ProfileImageGalleryState,
} from '../../ai-instances/profileImageGalleryModel'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import {
  uploadImageFileToAssetUrl,
  validateImageFile,
} from '../../../utils/imageAssetUpload'

interface StoreState {
  miniAIProfileSheetOpen: boolean
  miniEditingAIInstanceId: string | null
  closeMiniAIProfileSheet: () => void
  openMiniAIProfileSheet: (aiInstanceId?: string | null) => void
  currentAI: AIInstance | null
  aiInstances: AIInstance[]
  setAiInstances: (instances: AIInstance[]) => void
  setCurrentAI: (ai: AIInstance | null) => void
}

interface MiniAIDraft {
  name: string
  description: string
  purpose: string
  category: string
  profile_image_url: string | null
  profile_image_urls: string[]
  previewIndex: number
}

function formatUpdatedAt(value: string | undefined, locale: string): string | null {
  if (!value) return null
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return null

  return new Intl.DateTimeFormat(locale === 'en' ? 'en-US' : 'ko-KR', {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  }).format(parsed)
}

function createDraft(source: AIInstance | null | undefined, fallbackCategory = ''): MiniAIDraft {
  const gallery = createProfileImageGalleryState(source?.profile_image_url, source?.profile_image_urls)
  return {
    name: source?.name?.trim() || '',
    description: source?.description?.trim() || '',
    purpose: source?.purpose?.trim() || '',
    category: source?.category?.trim() || fallbackCategory,
    profile_image_url: gallery.primaryUrl,
    profile_image_urls: gallery.urls,
    previewIndex: gallery.previewIndex,
  }
}

function upsertAIInstance(list: AIInstance[], nextAI: AIInstance): AIInstance[] {
  const nextId = nextAI.ai_instance_id?.trim()
  if (!nextId) return list

  let matched = false
  const nextList = list.map((item) => {
    if (item.ai_instance_id !== nextId) return item
    matched = true
    return { ...item, ...nextAI }
  })

  return matched ? nextList : [nextAI, ...nextList]
}

function MiniAIProfileSheet() {
  const { t, locale } = useTranslation()
  const {
    miniAIProfileSheetOpen,
    miniEditingAIInstanceId,
    openMiniAIProfileSheet,
    closeMiniAIProfileSheet,
    currentAI,
    aiInstances,
    setAiInstances,
    setCurrentAI,
  } = useStore((state) => ({
    miniAIProfileSheetOpen: (state as { miniAIProfileSheetOpen?: boolean }).miniAIProfileSheetOpen ?? false,
    miniEditingAIInstanceId: (state as { miniEditingAIInstanceId?: string | null }).miniEditingAIInstanceId ?? null,
    openMiniAIProfileSheet: (state as { openMiniAIProfileSheet?: (aiInstanceId?: string | null) => void }).openMiniAIProfileSheet ?? (() => undefined),
    closeMiniAIProfileSheet: (state as { closeMiniAIProfileSheet?: () => void }).closeMiniAIProfileSheet ?? (() => undefined),
    currentAI: (state.currentAI as AIInstance | null) ?? null,
    aiInstances: (state.aiInstances as AIInstance[]) ?? [],
    setAiInstances: state.setAiInstances as (instances: AIInstance[]) => void,
    setCurrentAI: state.setCurrentAI as (ai: AIInstance | null) => void,
  }), shallow) as StoreState

  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const imageInputModeRef = useRef<'add' | 'replace'>('add')
  const [hydratedAI, setHydratedAI] = useState<AIInstance | null>(null)
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState(false)
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [isDeleting, setIsDeleting] = useState(false)
  const [uploadingImage, setUploadingImage] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [draft, setDraft] = useState<MiniAIDraft>(() => createDraft(null))
  const [confirmDelete, confirmDeleteModalProps, setDeleteConfirmLoading] = useConfirm('mini-ai-profile-delete')

  const isCreateMode = miniEditingAIInstanceId === null

  const fallbackAI = useMemo(() => {
    if (!miniEditingAIInstanceId) return null
    if (currentAI?.ai_instance_id === miniEditingAIInstanceId) return currentAI
    return aiInstances.find((item) => item?.ai_instance_id === miniEditingAIInstanceId) ?? null
  }, [aiInstances, currentAI, miniEditingAIInstanceId])

  const displayAI = hydratedAI ?? fallbackAI

  useEffect(() => {
    if (!miniAIProfileSheetOpen) {
      setHydratedAI(null)
      setLoading(false)
      setLoadError(false)
      setEditing(false)
      setSaving(false)
      setIsDeleting(false)
      setUploadingImage(false)
      setFormError(null)
      setDraft(createDraft(null, INTELLIGENCE_CATEGORY.UNCATEGORIZED))
      return
    }

    if (isCreateMode) {
      setHydratedAI(null)
      setLoading(false)
      setLoadError(false)
      setEditing(true)
      setSaving(false)
      setIsDeleting(false)
      setUploadingImage(false)
      setFormError(null)
      setDraft(createDraft(null, INTELLIGENCE_CATEGORY.UNCATEGORIZED))
      return
    }

    let cancelled = false
    setHydratedAI((prev) => (prev?.ai_instance_id === miniEditingAIInstanceId ? prev : fallbackAI ?? null))
    setLoadError(false)
    setEditing(false)
    setLoading(true)

    void apiClient.getAIInstance(miniEditingAIInstanceId)
      .then((nextAI) => {
        if (cancelled) return
        setHydratedAI(nextAI ?? fallbackAI ?? null)
      })
      .catch(() => {
        if (cancelled) return
        setLoadError(true)
      })
      .finally(() => {
        if (cancelled) return
        setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [miniAIProfileSheetOpen, isCreateMode, miniEditingAIInstanceId, fallbackAI])

  useEffect(() => {
    if (!displayAI || editing) return
    setDraft(createDraft(displayAI))
  }, [displayAI, editing])

  const handleClose = useCallback(() => {
    setDraft(createDraft(isCreateMode ? null : displayAI, INTELLIGENCE_CATEGORY.UNCATEGORIZED))
    setEditing(false)
    setFormError(null)
    closeMiniAIProfileSheet()
  }, [closeMiniAIProfileSheet, displayAI, isCreateMode])

  useEffect(() => {
    if (!miniAIProfileSheetOpen) return

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (isCreateMode) {
          handleClose()
          return
        }

        if (editing) {
          setDraft(createDraft(displayAI))
          setEditing(false)
          setFormError(null)
          return
        }
        closeMiniAIProfileSheet()
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [miniAIProfileSheetOpen, closeMiniAIProfileSheet, displayAI, editing, handleClose, isCreateMode])

  if (!miniAIProfileSheetOpen || typeof document === 'undefined') {
    return null
  }

  const draftGallery: ProfileImageGalleryState = {
    primaryUrl: draft.profile_image_url,
    urls: draft.profile_image_urls,
    previewIndex: draft.previewIndex,
  }
  const displayGallery = createProfileImageGalleryState(displayAI?.profile_image_url, displayAI?.profile_image_urls)
  const activeGallery = editing || isCreateMode ? draftGallery : displayGallery
  const profileImageUrl = toRenderableProfileImageUrl(activeGallery.urls[activeGallery.previewIndex] ?? activeGallery.primaryUrl)
  const isCurrentAI = Boolean(
    displayAI?.ai_instance_id &&
    currentAI?.ai_instance_id === displayAI.ai_instance_id
  )
  const rawCategory = isCreateMode
    ? draft.category.trim()
    : displayAI?.category?.trim() || ''
  const category = rawCategory
    ? formatCompactIntelligenceCategoryLabel(rawCategory)
    : t('chatMini.profileSheet.categoryFallback')
  const updatedAt = isCreateMode ? null : formatUpdatedAt(displayAI?.updated_at, locale)
  const description = isCreateMode
    ? draft.description.trim()
    : displayAI?.description?.trim() || ''
  const purpose = isCreateMode
    ? draft.purpose.trim()
    : displayAI?.purpose?.trim() || ''
  const isReadyForDisplay = isCreateMode || Boolean(displayAI)
  const showLoadingState = !isCreateMode && loading && !displayAI
  const showSyncingBadge = !isCreateMode && loading && Boolean(displayAI) && !editing
  const sheetTitle = isCreateMode ? t('aiInstanceEditor.header.createTitle') : t('chatMini.profileSheet.title')
  const sheetDescription = isCreateMode
    ? t('aiInstanceEditor.header.createDescription')
    : editing
      ? t('aiInstanceEditor.header.editDescription')
      : t('chatMini.profileSheet.subtitle')

  const handleDraftChange = (field: 'name' | 'description' | 'purpose' | 'category', value: string) => {
    setDraft((prev) => ({ ...prev, [field]: value }))
  }

  const applyDraftGallery = (gallery: ProfileImageGalleryState) => {
    setDraft((prev) => ({
      ...prev,
      profile_image_url: gallery.primaryUrl,
      profile_image_urls: gallery.urls,
      previewIndex: gallery.previewIndex,
    }))
  }

  const openImagePicker = (mode: 'add' | 'replace') => {
    imageInputModeRef.current = mode
    fileInputRef.current?.click()
  }

  const handleBeginEdit = () => {
    setDraft(createDraft(displayAI))
    setFormError(null)
    setEditing(true)
  }

  const handleCancelEdit = () => {
    if (isCreateMode) {
      handleClose()
      return
    }

    setDraft(createDraft(displayAI))
    setFormError(null)
    setEditing(false)
  }

  const handleDeleteAI = async () => {
    if (isCreateMode || !miniEditingAIInstanceId) return

    const confirmed = await confirmDelete({
      title: t('aiInstanceEditor.actions.releaseIdentityConfirmTitle'),
      message: t('aiInstanceEditor.actions.releaseIdentityConfirmMessage'),
      confirmText: t('aiInstanceEditor.actions.releaseIdentity'),
      cancelText: t('common.cancel'),
      variant: 'warning',
    })
    if (!confirmed) return

    setIsDeleting(true)
    setDeleteConfirmLoading(true)
    setFormError(null)
    try {
      await apiClient.deleteAIInstance(miniEditingAIInstanceId)
      const nextInstances = aiInstances.filter((item) => item.ai_instance_id !== miniEditingAIInstanceId)
      setAiInstances(nextInstances)
      if (currentAI?.ai_instance_id === miniEditingAIInstanceId) {
        setCurrentAI(null)
      }
      handleClose()
    } catch (error) {
      const message = error instanceof Error ? error.message : t('common.error')
      setFormError(message)
    } finally {
      setDeleteConfirmLoading(false)
      setIsDeleting(false)
    }
  }

  const handleImageFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    if (!file) return

    const validationError = validateImageFile(file)
    if (validationError) {
      setFormError(validationError)
      event.target.value = ''
      return
    }

    setUploadingImage(true)
    setFormError(null)
    try {
      const assetUrl = await uploadImageFileToAssetUrl(file)
      applyDraftGallery(
        imageInputModeRef.current === 'replace'
          ? replaceProfileImage(draftGallery, assetUrl)
          : addProfileImage(draftGallery, assetUrl)
      )
    } catch (error) {
      const message = error instanceof Error ? error.message : t('common.error')
      setFormError(message)
    } finally {
      setUploadingImage(false)
      event.target.value = ''
    }
  }

  const handleSave = async () => {
    if (!draft.name.trim()) {
      setFormError(t('aiInstanceEditor.errors.nameRequired'))
      return
    }

    let normalizedCategory: string
    try {
      normalizedCategory = normalizeIntelligenceCategoryPath(draft.category)
    } catch {
      setFormError(t('aiInstanceEditor.errors.invalidCategory'))
      return
    }

    setSaving(true)
    setFormError(null)
    try {
      const payload = {
        name: draft.name.trim(),
        description: draft.description.trim(),
        purpose: draft.purpose.trim(),
        category: normalizedCategory,
        profile_image_url: draft.profile_image_url,
        profile_image_urls: draft.profile_image_urls,
      }
      const updated = isCreateMode
        ? await apiClient.createAIInstance(payload)
        : await apiClient.updateAIInstance(miniEditingAIInstanceId, payload)

      const resolvedAIInstanceId = String(
        (isCreateMode ? updated?.ai_instance_id : miniEditingAIInstanceId) || ''
      ).trim()

      const nextAI: AIInstance = {
        ...(displayAI ?? {}),
        ...updated,
        ai_instance_id: resolvedAIInstanceId || undefined,
        name: updated?.name || draft.name.trim(),
        description: updated?.description ?? draft.description.trim(),
        purpose: updated?.purpose ?? draft.purpose.trim(),
        category: updated?.category || normalizedCategory,
        profile_image_url: updated?.profile_image_url ?? draft.profile_image_url,
        profile_image_urls: updated?.profile_image_urls ?? draft.profile_image_urls,
      }

      setHydratedAI(nextAI)
      setAiInstances(upsertAIInstance(aiInstances, nextAI))
      if (isCreateMode) {
        if (resolvedAIInstanceId) {
          openMiniAIProfileSheet(resolvedAIInstanceId)
        }
      } else if (currentAI?.ai_instance_id === miniEditingAIInstanceId) {
        setCurrentAI({ ...(currentAI ?? {}), ...nextAI })
      }
      setDraft(createDraft(nextAI))
      setEditing(false)
      setLoadError(false)
    } catch (error) {
      const message = error instanceof Error ? error.message : t('common.error')
      setFormError(message)
    } finally {
      setSaving(false)
    }
  }

  return createPortal(
    <div className="modal-mobile-native-overlay fixed inset-0 z-[120] flex items-end justify-center sm:items-center sm:p-4">
      <button
        type="button"
        className="absolute inset-0"
        onClick={handleClose}
        aria-label={t('chatMini.profileSheet.closeBackdrop')}
      />

      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby="mini-ai-profile-title"
        className="modal-mobile-native-shell relative z-[121] flex w-full min-h-[72svh] max-h-[88svh] flex-col overflow-hidden rounded-none border-0 bg-ide-bg shadow-[var(--elevation-transient)] sm:min-h-0 sm:max-h-[min(88vh,760px)] sm:max-w-xl sm:rounded-[30px] sm:border sm:border-ide-border/70"
      >
        <div className="modal-mobile-native-header border-b border-ide-border/50 px-4 pb-4 pt-3 sm:px-5">
          <div className="modal-mobile-native-handle" aria-hidden="true" />
          <div className="mx-auto mb-3 h-1.5 w-12 rounded-full sm:hidden" />

          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h2 id="mini-ai-profile-title" className="text-base font-semibold text-ide-text">
                  {sheetTitle}
                </h2>
                {showSyncingBadge ? (
                  <span className="inline-flex items-center gap-1 rounded-full px-2 py-1 text-[11px] font-medium text-ide-accent">
                    <Loader2 size={11} className="animate-spin" />
                    {t('chatMini.profileSheet.syncing')}
                  </span>
                ) : null}
                {editing && !isCreateMode ? (
                  <span className="inline-flex items-center rounded-full px-2 py-1 text-[11px] font-medium text-ide-accent">
                    {t('common.edit')}
                  </span>
                ) : null}
              </div>
              <p className="mt-1 max-w-[32rem] text-xs leading-5 text-ide-muted">
                {sheetDescription}
              </p>
            </div>

            <div className="flex shrink-0 items-center gap-2">
              {!editing && displayAI ? (
                <button
                  type="button"
                  onClick={handleBeginEdit}
                  className="btn-icon shrink-0"
                  aria-label={t('common.edit')}
                  title={t('common.edit')}
                >
                  <Pencil size={15} className="text-ide-muted" />
                </button>
              ) : null}
              {!editing && displayAI?.ai_instance_id ? (
                <button
                  type="button"
                  onClick={handleDeleteAI}
                  disabled={isDeleting}
                  className="btn-icon shrink-0 text-ide-error"
                  aria-label={t('aiInstanceEditor.actions.releaseIdentity')}
                  title={t('aiInstanceEditor.actions.releaseIdentity')}
                >
                  {isDeleting ? <Loader2 size={15} className="animate-spin" /> : <Trash2 size={15} />}
                </button>
              ) : null}
              <button
                type="button"
                onClick={handleClose}
                className="btn-icon shrink-0"
                aria-label={t('common.close')}
              >
                <X size={16} className="text-ide-muted" />
              </button>
            </div>
          </div>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto px-4 pb-[calc(1.25rem+env(safe-area-inset-bottom))] pt-4 sm:px-5 sm:pb-5">
          <div className="pr-1">
            {showLoadingState ? (
              <div className="flex min-h-40 flex-col items-center justify-center gap-3 text-center">
                <div className="flex h-16 w-16 items-center justify-center rounded-2xl text-ide-accent">
                  <Loader2 size={24} className="animate-spin" />
                </div>
                <p className="text-sm font-medium text-ide-text">{t('common.loading')}</p>
              </div>
            ) : isReadyForDisplay ? (
              <>
                <div className="rounded-[24px] border border-ide-border/60 bg-ide-bg-secondary/80 px-4 py-4 shadow-[var(--elevation-inset)]">
                  <div className="flex items-start gap-4">
                    <div className="relative shrink-0">
                      {editing ? (
                        <>
                          <input
                            ref={fileInputRef}
                            type="file"
                            accept="image/png,image/jpeg,image/svg+xml,image/gif,image/webp"
                            className="hidden"
                            onChange={handleImageFileChange}
                          />
                          {uploadingImage ? (
                            <div className="flex h-20 w-20 items-center justify-center rounded-[24px] bg-ide-elevated text-ide-accent">
                              <Loader2 size={28} className="animate-spin" />
                            </div>
                          ) : (
                            <ProfileImageGallery
                              state={draftGallery}
                              aiInstanceId={displayAI?.ai_instance_id || miniEditingAIInstanceId}
                              alt={t('aiInstanceEditor.image.profileAlt')}
                              variant="compact"
                              disabled={saving}
                              onPrevious={() => applyDraftGallery(moveProfileImagePreview(draftGallery, -1))}
                              onNext={() => applyDraftGallery(moveProfileImagePreview(draftGallery, 1))}
                              onAdd={() => openImagePicker('add')}
                              onEdit={() => openImagePicker('replace')}
                              onDelete={() => {
                                const result = deletePreviewedProfileImage(draftGallery)
                                if (!result.ok) {
                                  setFormError(t('aiInstanceEditor.image.primaryDeleteBlocked'))
                                  return
                                }
                                setFormError(null)
                                applyDraftGallery(result.state)
                              }}
                              onSetPrimary={() => applyDraftGallery(setPreviewedProfileImageAsPrimary(draftGallery))}
                              labels={{
                                previous: t('aiInstanceEditor.image.previous'),
                                next: t('aiInstanceEditor.image.next'),
                                add: t('aiInstanceEditor.image.add'),
                                edit: t('aiInstanceEditor.image.editTooltip'),
                                delete: t('aiInstanceEditor.image.removeTooltip'),
                                setPrimary: t('aiInstanceEditor.image.setPrimary'),
                                primary: t('aiInstanceEditor.image.primary'),
                                count: t('aiInstanceEditor.image.count', { current: draftGallery.previewIndex + 1, max: 5 }),
                              }}
                            />
                          )}
                        </>
                      ) : (
                        <AIIdentityAvatar
                          ai={displayAI}
                          aiInstanceId={displayAI?.ai_instance_id || miniEditingAIInstanceId}
                          profileImageUrl={profileImageUrl}
                          alt={displayAI?.name || 'AI'}
                          size={80}
                          imageShape="rounded"
                        />
                      )}
                    </div>

                    <div className="min-w-0 flex-1">
                      {editing ? (
                        <div className="space-y-3">
                          <div>
                            <label className="mb-1 block text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">
                              {t('aiInstanceEditor.fields.name')}
                            </label>
                            <input
                              value={draft.name}
                              onChange={(event) => handleDraftChange('name', event.target.value)}
                              placeholder={t('aiInstanceEditor.fields.namePlaceholder')}
                              className="calm-focus-field w-full rounded-2xl border border-ide-border/70 bg-ide-bg px-3 py-2.5 text-sm text-ide-text outline-none transition"
                              disabled={saving}
                            />
                          </div>

                          <div>
                            <label className="mb-1 block text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">
                              {t('aiInstanceEditor.fields.category')}
                            </label>
                            <input
                              value={draft.category}
                              onChange={(event) => handleDraftChange('category', event.target.value)}
                              placeholder={t('aiInstanceEditor.fields.categoryPlaceholder')}
                              className="calm-focus-field w-full rounded-2xl border border-ide-border/70 bg-ide-bg px-3 py-2.5 text-sm text-ide-text outline-none transition"
                              disabled={saving}
                            />
                          </div>
                        </div>
                      ) : (
                        <>
                          <div className="flex flex-wrap items-center gap-2">
                            <h3 className="text-lg font-semibold text-ide-text break-words">
                              {displayAI?.name || 'AI'}
                            </h3>
                            {isCurrentAI ? (
                              <span className="inline-flex items-center rounded-full px-2 py-1 text-[11px] font-medium text-ide-accent">
                                {t('chatMini.profileSheet.currentBadge')}
                              </span>
                            ) : null}
                          </div>

                          <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-ide-muted">
                            <span
                              className="inline-flex max-w-full items-center rounded-full bg-ide-bg px-2.5 py-1"
                              title={rawCategory || undefined}
                            >
                              {t('aiInstanceEditor.fields.category')}: {category}
                            </span>
                            {updatedAt ? (
                              <span className="inline-flex items-center rounded-full bg-ide-bg px-2.5 py-1">
                                {t('chatMini.profileSheet.updatedLabel')}: {updatedAt}
                              </span>
                            ) : null}
                          </div>
                        </>
                      )}
                    </div>
                  </div>
                </div>

                <div className="mt-4 rounded-[24px] border border-ide-border/60 px-4 py-4">
                  <div className="mb-2 flex items-center justify-between gap-3">
                    <p className="text-[11px] font-medium uppercase tracking-[0.16em] text-ide-muted">
                      {t('aiInstanceEditor.fields.purpose')}
                    </p>
                  </div>

                  {editing ? (
                    <>
                      <textarea
                        value={draft.purpose}
                        onChange={(event) => handleDraftChange('purpose', event.target.value)}
                        placeholder={t('aiInstanceEditor.fields.purposePlaceholder')}
                        className="calm-focus-field min-h-[128px] w-full rounded-2xl border border-ide-border/70 bg-ide-bg px-3 py-3 text-sm leading-6 text-ide-text outline-none transition"
                        disabled={saving}
                      />
                      <p className="mt-2 text-[11px] leading-5 text-ide-muted">
                        {t('aiInstanceEditor.fields.purposeHint')}
                      </p>
                    </>
                  ) : (
                    <p className="whitespace-pre-wrap break-words text-[15px] leading-7 text-ide-text/92">
                      {purpose || t('chatMini.profileSheet.noPurpose')}
                    </p>
                  )}
                </div>

                <div className="mt-4 rounded-[24px] border border-ide-border/60 px-4 py-4">
                  <div className="mb-2 flex items-center justify-between gap-3">
                    <p className="text-[11px] font-medium uppercase tracking-[0.16em] text-ide-muted">
                      {editing ? t('aiInstanceEditor.fields.description') : t('common.profile')}
                    </p>
                  </div>

                  {editing ? (
                    <textarea
                      value={draft.description}
                      onChange={(event) => handleDraftChange('description', event.target.value)}
                      placeholder={t('aiInstanceEditor.fields.descriptionPlaceholder')}
                      className="calm-focus-field min-h-[220px] w-full rounded-2xl border border-ide-border/70 bg-ide-bg px-3 py-3 text-sm leading-6 text-ide-text outline-none transition"
                      disabled={saving}
                    />
                  ) : (
                    <p className="whitespace-pre-wrap break-words text-[15px] leading-7 text-ide-text/92">
                      {description || t('chatMini.profileSheet.noDescription')}
                    </p>
                  )}
                </div>

                {formError ? (
                  <p className="mt-3 rounded-2xl px-3 py-2 text-xs text-ide-error">
                    {formError}
                  </p>
                ) : null}

                {loadError && !editing ? (
                  <p className="mt-3 text-xs text-ide-error">
                    {t('common.error')}
                  </p>
                ) : null}

                {editing ? (
                  <div className="mt-5 flex items-center justify-end gap-2">
                    <button
                      type="button"
                      onClick={handleCancelEdit}
                      className="rounded-2xl border border-ide-border/70 px-4 py-2.5 text-sm font-medium text-ide-text transition"
                      disabled={saving || uploadingImage}
                    >
                      {t('common.cancel')}
                    </button>
                    <button
                      type="button"
                      onClick={handleSave}
                      className="inline-flex items-center gap-2 rounded-2xl bg-ide-accent px-4 py-2.5 text-sm font-semibold text-ide-bg transition hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-60"
                      disabled={saving || uploadingImage}
                    >
                      {saving ? <Loader2 size={15} className="animate-spin" /> : <Save size={15} />}
                      {saving ? t('aiInstanceEditor.actions.saving') : t('aiInstanceEditor.actions.saveChanges')}
                    </button>
                  </div>
                ) : null}
              </>
            ) : (
              <div className="flex min-h-40 flex-col items-center justify-center gap-3 text-center">
                <div className="flex h-16 w-16 items-center justify-center rounded-2xl text-ide-error">
                  <Bot size={24} />
                </div>
                <p className="text-sm font-medium text-ide-text">{t('common.error')}</p>
              </div>
            )}
          </div>
        </div>
        <ConfirmModal {...confirmDeleteModalProps} />
      </section>
    </div>,
    document.body
  )
}

export default memo(MiniAIProfileSheet)
