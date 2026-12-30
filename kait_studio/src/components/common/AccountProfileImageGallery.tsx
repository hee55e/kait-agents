import { useId, useRef, useState } from 'react'
import { Check, Plus, SlidersHorizontal, User, X } from 'lucide-react'
import { useTranslation } from '../../locales'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { PROFILE_IMAGE_GALLERY_MAX } from '../ai-instances/profileImageGalleryModel'
import type { AccountProfileImageEditor } from './useAccountProfileImages'

function AvatarImage({ url, alt = '' }: { url: string | null; alt?: string }) {
  const [failed, setFailed] = useState(false)
  const src = toRenderableProfileImageUrl(url)
  if (!src || failed) return <User size="50%" className="text-ide-muted" role={alt ? 'img' : undefined} aria-label={alt || undefined} aria-hidden={alt ? undefined : true} />
  return <img src={src} alt={alt} className="h-full w-full object-cover" draggable={false} onError={() => setFailed(true)} />
}

export function AccountProfilePortrait({ url }: { url: string | null }) {
  const { t } = useTranslation()
  return (
    <div className="grid h-14 w-14 shrink-0 place-items-center overflow-hidden rounded-full bg-ide-border/30 sm:h-16 sm:w-16">
      <AvatarImage key={url} url={url} alt={t('userSettings.profile.imageAlt')} />
    </div>
  )
}

const control = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-xl px-3 text-sm font-semibold leading-snug text-ide-text hover:bg-ide-border/45 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ide-accent disabled:opacity-45'

export default function AccountProfileImageGallery({ editor, onSave, disabled = false }: {
  editor: AccountProfileImageEditor
  onSave: () => void | Promise<void>
  disabled?: boolean
}) {
  const { t } = useTranslation()
  const titleId = useId()
  const dialogTitleId = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const manageButton = useRef<HTMLButtonElement>(null)
  const addButton = useRef<HTMLButtonElement>(null)
  const { urls, primaryUrl, previewIndex } = editor.gallery
  const selected = urls[previewIndex]
  const isPrimary = Boolean(selected && selected === primaryUrl)
  const busy = disabled || editor.uploading
  const blockedDelete = isPrimary && urls.length > 1

  function renderPhotos(managing = false) {
    return urls.map((url, index) => {
      const primary = url === primaryUrl
      return (
        <button key={url} type="button" aria-pressed={index === previewIndex}
          aria-label={t(primary ? 'userSettings.profile.gallery.primaryPhoto' : 'userSettings.profile.gallery.photo', { index: index + 1 })}
          onClick={() => editor.onSelect(index)} disabled={busy}
          className={`relative grid shrink-0 place-items-center rounded-[14px] bg-ide-border/25 transition-[box-shadow] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ide-accent ${managing ? 'h-12 w-12' : 'h-16 w-16 sm:h-[74px] sm:w-[74px]'} ${index === previewIndex ? 'ring-2 ring-ide-accent ring-offset-2 ring-offset-ide-bg' : 'hover:ring-2 hover:ring-ide-border'}`}>
          <span className="grid h-full w-full place-items-center overflow-hidden rounded-[inherit]"><AvatarImage url={url} /></span>
          {primary && <span className="absolute -bottom-1 -right-1 grid h-[22px] w-[22px] place-items-center rounded-full border-2 border-ide-bg bg-ide-accent text-white"><Check size={13} strokeWidth={2.5} aria-hidden="true" /></span>}
        </button>
      )
    })
  }

  return (
    <section aria-labelledby={titleId} className="min-w-0 [word-break:keep-all] [overflow-wrap:anywhere]">
      <input ref={editor.fileRef} type="file" className="hidden" accept={editor.accept} onChange={editor.onFileSelect} disabled={busy} />
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 id={titleId} className="text-base font-semibold leading-snug text-ide-text">{t('userSettings.profile.gallery.title')}</h3>
          <p className="mt-1 text-sm leading-[1.55] text-ide-muted">{t('userSettings.profile.gallery.intro')}</p>
        </div>
        <span className="shrink-0 text-xs leading-6 tabular-nums text-ide-muted">{t('userSettings.profile.gallery.capacity', { count: urls.length, max: PROFILE_IMAGE_GALLERY_MAX })}</span>
      </div>
      <div className="mt-4 flex flex-wrap items-start gap-3">
        {renderPhotos()}
        {urls.length < PROFILE_IMAGE_GALLERY_MAX && (
          <button ref={addButton} type="button" onClick={editor.onAdd} disabled={busy} className="grid h-16 w-16 shrink-0 content-center justify-items-center gap-1 rounded-[14px] border border-dashed border-ide-muted/60 px-1 text-center text-xs font-medium leading-tight text-ide-text hover:bg-ide-border/25 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ide-accent disabled:opacity-45 sm:h-[74px] sm:w-[74px]">
            <Plus size={17} aria-hidden="true" />{t('userSettings.profile.gallery.add')}
          </button>
        )}
      </div>
      <div className="mt-4 flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-2">
        {isPrimary ? (
          <span className="rounded-md bg-ide-accent/10 px-2 py-1 text-xs font-semibold text-ide-accent">{t('userSettings.profile.gallery.primary')}</span>
        ) : selected ? (
          <button type="button" onClick={editor.onSetPrimary} disabled={busy} className={`${control} bg-ide-accent/10`}><Check size={16} aria-hidden="true" />{t('userSettings.profile.gallery.setPrimary')}</button>
        ) : <span className="text-sm text-ide-muted">{t('userSettings.profile.gallery.empty')}</span>}
        {urls.length > 0 && <button ref={manageButton} type="button" onClick={() => dialog.current?.showModal()} disabled={busy} className={`${control} bg-ide-border/25`}><SlidersHorizontal size={16} aria-hidden="true" />{t('userSettings.profile.gallery.manage')}</button>}
      </div>
      {editor.uploading && <p role="status" className="mt-2 text-sm text-ide-muted">{t('common.loading')}</p>}
      {editor.error && <p role="alert" className="mt-2 text-sm text-status-error">{editor.error}</p>}
      {editor.imageUpdate && (
        <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-ide-border/70 pt-3">
          <p role="status" className="text-sm text-ide-muted">{t('userSettings.profile.gallery.unsaved')}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={() => { editor.onReset(); (manageButton.current ?? addButton.current)?.focus() }} disabled={busy} className={control}>{t('userSettings.profile.gallery.discard')}</button>
            <button type="button" onClick={onSave} disabled={busy} className="btn-primary min-h-11">{t('userSettings.profile.gallery.save')}</button>
          </div>
        </div>
      )}
      <dialog ref={dialog} aria-labelledby={dialogTitleId} onClose={() => (manageButton.current ?? addButton.current)?.focus()}
        className="fixed inset-0 m-auto max-h-[calc(100%-2rem)] w-[min(26rem,calc(100%-1.5rem))] max-w-none overflow-y-auto rounded-2xl border border-ide-border bg-ide-bg p-5 text-ide-text shadow-2xl backdrop:bg-black/40">
        <header className="flex items-start justify-between gap-2">
          <div><h3 id={dialogTitleId} className="text-lg font-semibold">{t('userSettings.profile.gallery.manage')}</h3><p className="mt-1 text-sm leading-normal text-ide-muted">{t('userSettings.profile.gallery.help', { max: PROFILE_IMAGE_GALLERY_MAX })}</p></div>
          <button type="button" autoFocus aria-label={t('common.close')} onClick={() => dialog.current?.close()} className={`${control} min-w-11`}><X size={18} aria-hidden="true" /></button>
        </header>
        <div className="my-5 flex flex-wrap gap-3">{renderPhotos(true)}</div>
        <p className="text-sm leading-normal text-ide-muted">{t(blockedDelete ? 'userSettings.profile.gallery.primaryDeleteBlocked' : 'userSettings.profile.gallery.removalHint')}</p>
        <div className="mt-4 flex flex-wrap gap-2">
          <button type="button" onClick={() => { dialog.current?.close(); editor.onReplace() }} disabled={busy || !selected} className={`${control} bg-ide-border/25`}>{t('userSettings.profile.gallery.replace')}</button>
          <button type="button" onClick={() => { editor.onDelete(); dialog.current?.close() }} disabled={busy || blockedDelete || !selected} className={`${control} bg-ide-border/25 !text-status-error`}>{t('userSettings.profile.gallery.remove')}</button>
        </div>
      </dialog>
    </section>
  )
}
