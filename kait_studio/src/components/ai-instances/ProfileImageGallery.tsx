import { useId, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { ChevronLeft, ChevronRight, Check, ImagePlus, Maximize2, Plus, SlidersHorizontal, X, Pencil, Star, Trash2 } from 'lucide-react'

import { useTranslation } from '../../locales'
import { useModalLifecycle } from '../ui/modalLifecycle'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import { PROFILE_IMAGE_GALLERY_MAX, type ProfileImageGalleryState } from './profileImageGalleryModel'

interface ProfileImageGalleryProps {
  state: ProfileImageGalleryState
  aiInstanceId?: string | null
  alt: string
  renderAvatar?: (url: string | null, size: number) => ReactNode
  variant?: 'compact' | 'full'
  showActionLabels?: boolean
  disabled?: boolean
  onPrevious: () => void
  onNext: () => void
  onAdd: () => void
  onEdit: () => void
  onDelete: () => void
  onSetPrimary: () => void
  labels: {
    previous: string
    next: string
    add: string
    edit: string
    delete: string
    setPrimary: string
    primary: string
    count: string
  }
}

export default function ProfileImageGallery({
  state,
  aiInstanceId,
  alt,
  renderAvatar,
  variant = 'full',
  showActionLabels = variant === 'full',
  disabled = false,
  onPrevious,
  onNext,
  onAdd,
  onEdit,
  onDelete,
  onSetPrimary,
  labels,
}: ProfileImageGalleryProps) {
  const currentUrl = state.urls[state.previewIndex] ?? null
  const renderableUrl = toRenderableProfileImageUrl(currentUrl)
  const multiple = state.urls.length > 1
  const isPrimary = Boolean(currentUrl && currentUrl === state.primaryUrl)
  const size = variant === 'compact' ? 80 : 112

  return (
    <div className={`flex flex-col items-center ${variant === 'compact' ? 'gap-2' : 'gap-3'}`}>
      <div className="flex items-center gap-2">
        {multiple ? (
          <button type="button" className="btn-icon" onClick={onPrevious} disabled={disabled} aria-label={labels.previous}>
            <ChevronLeft size={16} />
          </button>
        ) : null}
        <div className="relative">
          {renderAvatar ? renderAvatar(renderableUrl, size) : (
            <AIIdentityAvatar
              aiInstanceId={aiInstanceId}
              profileImageUrl={renderableUrl}
              alt={alt}
              size={size}
              imageShape="rounded"
            />
          )}
          {isPrimary && currentUrl ? (
            <span className="absolute -bottom-2 left-1/2 -translate-x-1/2 whitespace-nowrap rounded-full bg-ide-accent px-2 py-0.5 text-[10px] font-semibold text-ide-bg">
              {labels.primary}
            </span>
          ) : null}
        </div>
        {multiple ? (
          <button type="button" className="btn-icon" onClick={onNext} disabled={disabled} aria-label={labels.next}>
            <ChevronRight size={16} />
          </button>
        ) : null}
      </div>

      {multiple ? <span className="text-[11px] text-ide-muted">{labels.count}</span> : null}

      <div className="flex flex-wrap items-center justify-center gap-2">
        <button
          type="button"
          onClick={onAdd}
          disabled={disabled || state.urls.length >= PROFILE_IMAGE_GALLERY_MAX}
          className="btn-tactile text-xs"
          aria-label={labels.add}
          title={labels.add}
        >
          <ImagePlus size={14} />
          {showActionLabels ? labels.add : null}
        </button>
        {currentUrl ? (
          <>
            <button type="button" onClick={onEdit} disabled={disabled} className="btn-tactile text-xs" aria-label={labels.edit} title={labels.edit}>
              <Pencil size={14} />
            </button>
            <button type="button" onClick={onDelete} disabled={disabled} className="btn-tactile text-xs hover:!text-ide-error" aria-label={labels.delete} title={labels.delete}>
              <Trash2 size={14} />
            </button>
            {multiple && !isPrimary ? (
              <button type="button" onClick={onSetPrimary} disabled={disabled} className="btn-tactile text-xs" aria-label={labels.setPrimary} title={labels.setPrimary}>
                <Star size={14} />
                {showActionLabels ? labels.setPrimary : null}
              </button>
            ) : null}
          </>
        ) : null}
      </div>
    </div>
  )
}

/** Full editor gallery. The compact profile sheet keeps its carousel. */
export function ProfileImageGalleryStrip({ state, disabled = false, uploading = false, onSelect, onAdd, onEdit, onDelete, onExpand, onSetPrimary }: {
  state: ProfileImageGalleryState
  disabled?: boolean
  uploading?: boolean
  onSelect: (index: number) => void
  onAdd: () => void
  onEdit: () => void
  onDelete: () => void
  onExpand: () => void
  onSetPrimary: () => void
}) {
  const { t } = useTranslation()
  const id = useId()
  const dialog = useRef<HTMLDivElement>(null)
  const add = useRef<HTMLButtonElement>(null)
  const [open, setOpen] = useState(false)
  useModalLifecycle({ open, containerRef: dialog, onEscape: () => setOpen(false), trapFocus: true })
  const { urls, primaryUrl, previewIndex } = state
  const selected = urls[previewIndex]
  const primary = Boolean(selected && primaryUrl === selected)
  const canPreview = Boolean(toRenderableProfileImageUrl(selected))
  const deleteBlocked = primary && urls.length > 1
  const group = (managing: boolean) => urls.map((url, i) => (
    <button key={url} type="button" aria-pressed={previewIndex === i} disabled={disabled}
      aria-label={t(url === primaryUrl ? 'aiInstanceEditor.layout.primaryImage' : 'aiInstanceEditor.layout.imageNumber', { index: i + 1 })}
      onClick={() => onSelect(i)}
      className={`relative grid shrink-0 place-items-center rounded-[14px] bg-ide-border/25 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ide-accent ${managing ? 'h-12 w-12' : 'h-16 w-16 sm:h-[74px] sm:w-[74px]'} ${previewIndex === i ? 'ring-2 ring-ide-accent ring-offset-2 ring-offset-ide-bg' : 'hover:ring-2 hover:ring-ide-border'}`}>
      <span className="grid h-full w-full place-items-center overflow-hidden rounded-[inherit]" aria-hidden="true">
        <AIIdentityAvatar profileImageUrl={toRenderableProfileImageUrl(url)} alt="" size={managing ? 44 : 60} imageShape="rounded" />
      </span>
      {url === primaryUrl && <span className="absolute -bottom-1 -right-1 grid h-[22px] w-[22px] place-items-center rounded-full border-2 border-ide-bg bg-ide-accent text-ide-bg"><Check size={13} strokeWidth={2.5} aria-hidden="true" /></span>}
    </button>
  ))
  return (
    <section className="ai-editor-profile-fields min-w-0 [word-break:keep-all]" aria-labelledby={`${id}-images`}>
      <div className="flex items-start justify-between gap-3">
        <div><h3 id={`${id}-images`} className="text-base font-semibold text-ide-text">{t('aiInstanceEditor.layout.images')}</h3><p className="mt-1 text-sm text-ide-muted">{t('aiInstanceEditor.layout.imageHint')}</p></div>
        <span className="shrink-0 text-xs leading-6 tabular-nums text-ide-muted">{t('userSettings.profile.gallery.capacity', { count: urls.length, max: PROFILE_IMAGE_GALLERY_MAX })}</span>
      </div>
      <div className="mt-4 flex flex-wrap gap-3">
        {group(false)}
        {urls.length < PROFILE_IMAGE_GALLERY_MAX && <button ref={add} type="button" disabled={disabled} onClick={onAdd} className="grid h-16 w-16 shrink-0 content-center justify-items-center gap-1 rounded-[14px] border border-dashed border-ide-muted/60 px-1 text-center text-xs font-medium leading-tight text-ide-text hover:bg-ide-border/25 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ide-accent disabled:opacity-50 sm:h-[74px] sm:w-[74px]"><Plus size={17} aria-hidden="true" />{t('aiInstanceEditor.image.add')}</button>}
      </div>
      <div className="mt-4 flex min-h-11 flex-wrap items-center justify-between gap-2">
        {primary ? <span className="rounded-md bg-ide-accent/10 px-2 py-1 text-xs font-semibold text-ide-accent">{t('aiInstanceEditor.image.primary')}</span> : selected ? <button type="button" onClick={onSetPrimary} disabled={disabled} className="btn-tactile min-h-11 text-ide-accent"><Check size={15} aria-hidden="true" />{t('aiInstanceEditor.image.setPrimary')}</button> : <span className="text-sm text-ide-muted">{t('aiInstanceEditor.layout.emptyImages')}</span>}
        {selected && <div className="flex flex-wrap gap-2">
          <button type="button" onClick={onExpand} disabled={disabled || !canPreview} className="btn-tactile min-h-11"><Maximize2 size={14} aria-hidden="true" />{t('aiInstanceEditor.layout.expand')}</button>
          <button type="button" onClick={() => setOpen(true)} disabled={disabled} className="btn-tactile min-h-11"><SlidersHorizontal size={15} aria-hidden="true" />{t('aiInstanceEditor.layout.manageImages')}</button>
        </div>}
      </div>
      {uploading && <p role="status" className="mt-2 text-sm text-ide-muted">{t('common.loading')}</p>}
      {open && createPortal(<div className="modal-overlay-heavy z-modal" onClick={event => { if (event.target === event.currentTarget) setOpen(false) }}>
        <div ref={dialog} role="dialog" aria-modal="true" aria-labelledby={`${id}-manage`} tabIndex={-1} className="modal-surface-solid w-[min(28rem,calc(100%-1.5rem))] max-h-[calc(100dvh-1.5rem)] overflow-auto rounded-2xl border border-ide-border bg-ide-bg p-5 text-ide-text">
          <div className="flex items-start justify-between gap-3"><div><h3 id={`${id}-manage`} className="text-base font-semibold">{t('aiInstanceEditor.layout.manageImages')}</h3><p className="mt-1 text-sm text-ide-muted">{t('aiInstanceEditor.layout.imageLimits', { max: PROFILE_IMAGE_GALLERY_MAX })}</p></div><button type="button" onClick={() => setOpen(false)} className="btn-tactile min-h-11" aria-label={t('common.close')}><X size={16} aria-hidden="true" /></button></div>
          <div className="my-5 flex flex-wrap gap-3">{group(true)}</div>
          <p className="text-sm text-ide-muted">{t(deleteBlocked ? 'aiInstanceEditor.image.primaryDeleteBlocked' : 'aiInstanceEditor.layout.removeHint')}</p>
          <div className="mt-4 flex flex-wrap gap-2">
            <button type="button" className="btn-tactile min-h-11" disabled={disabled || !canPreview} onClick={() => { setOpen(false); onEdit() }}>{t('aiInstanceEditor.layout.editImage')}</button>
            <button type="button" className="btn-tactile min-h-11 text-ide-error" disabled={disabled || !selected || deleteBlocked} onClick={() => { onDelete(); setOpen(false); if (urls.length === 1) requestAnimationFrame(() => add.current?.focus()) }}>{t('aiInstanceEditor.layout.deleteImage')}</button>
          </div>
        </div>
      </div>, document.body)}
    </section>
  )
}
