import { useRef, useState } from 'react'
import { ImagePlus, Loader2, Trash2 } from 'lucide-react'
import { apiClient } from '../../api/client'
import { useTranslation } from '../../locales'
import { invalidateAvailableSkillsCache } from '../../resources/skillDiscoveryResource'
import SkillGlyph from './SkillGlyph'

function svgToDataUrl(svg: string): string {
  const bytes = new TextEncoder().encode(svg)
  let binary = ''
  for (const byte of bytes) binary += String.fromCharCode(byte)
  return `data:image/svg+xml;base64,${btoa(binary)}`
}

/** Accept a pasted URL, an uploaded asset path, or raw SVG markup. */
export function normalizeSkillIconInput(raw: string): string | null {
  const text = raw.trim()
  if (!text) return null
  if (/^<svg[\s>]/i.test(text) || /^<\?xml/i.test(text)) return svgToDataUrl(text)
  return text
}

/** Cheap pre-check mirroring the server's accepted reference shapes. */
export function looksLikeSkillIconReference(value: string): boolean {
  return /^(https?:\/\/|\/|data:image\/)/i.test(value)
    || /^[A-Za-z0-9][A-Za-z0-9/_-]*\.[A-Za-z0-9]+$/.test(value)
}

/**
 * Account-scoped presentation icon for one Skill name.
 *
 * Works for any visible Skill, including file-backed packages that have no DB
 * row. The icon never binds, activates or grants anything.
 */
export default function SkillIconEditor({ name, iconUrl, onChanged }: {
  name: string
  iconUrl?: string | null
  onChanged: (iconUrl: string | null) => void
}) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState<'upload' | 'save' | 'remove' | null>(null)
  const [error, setError] = useState<'upload' | 'save' | 'invalid' | null>(null)
  const [saved, setSaved] = useState(false)
  const fileRef = useRef<HTMLInputElement | null>(null)
  const pending = busy !== null

  const apply = async (value: string) => {
    const record = await apiClient.setSkillIcon(name, value)
    invalidateAvailableSkillsCache()
    onChanged(record.icon_url ?? value)
  }

  const onFile = async (file: File | undefined) => {
    if (!file || pending) return
    setBusy('upload'); setError(null); setSaved(false)
    try {
      const uploaded = await apiClient.uploadIdentityImage(file)
      if (!uploaded?.url) throw new Error('missing upload url')
      await apply(uploaded.url)
      setDraft('')
      setSaved(true)
    } catch {
      setError('upload')
    } finally {
      setBusy(null)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const onSave = async () => {
    if (pending) return
    const value = normalizeSkillIconInput(draft)
    if (!value) return
    if (!looksLikeSkillIconReference(value)) { setError('invalid'); setSaved(false); return }
    setBusy('save'); setError(null); setSaved(false)
    try {
      await apply(value)
      setDraft('')
      setSaved(true)
    } catch {
      setError('save')
    } finally {
      setBusy(null)
    }
  }

  const onRemove = async () => {
    if (pending) return
    setBusy('remove'); setError(null); setSaved(false)
    try {
      await apiClient.clearSkillIcon(name)
      invalidateAvailableSkillsCache()
      onChanged(null)
    } catch {
      setError('save')
    } finally {
      setBusy(null)
    }
  }

  const errorText = error === 'upload' ? t('skills.author.iconUploadFailed')
    : error === 'invalid' ? t('skills.author.iconInvalid')
      : error === 'save' ? t('skills.author.iconSaveFailed')
        : null

  return (
    <section className="space-y-3">
      <div className="flex items-center gap-3">
        <span className="sk-tile h-12 w-12 rounded-2xl">
          <SkillGlyph size={24} inheritColor iconUrl={iconUrl} fill />
        </span>
        <div className="min-w-0">
          <div className="text-sm font-semibold text-ide-text">{t('skills.author.icon')}</div>
          <div className="truncate text-xs text-ide-muted">{iconUrl ? name : t('skills.author.iconNone')}</div>
        </div>
      </div>
      <p className="text-xs leading-relaxed text-ide-muted">{t('skills.author.iconHint')}</p>
      <div className="flex flex-wrap items-center gap-2">
        <input
          ref={fileRef}
          type="file"
          accept="image/png,image/jpeg,image/svg+xml,image/gif,image/webp"
          className="hidden"
          aria-label={t('skills.author.iconUpload')}
          onChange={(event) => { void onFile(event.target.files?.[0]) }}
        />
        <button
          type="button"
          disabled={pending}
          onClick={() => fileRef.current?.click()}
          className="inline-flex min-h-9 items-center gap-2 rounded-lg bg-ide-panel px-3 text-sm font-semibold text-ide-text hover:bg-ide-hover disabled:opacity-50"
        >
          {busy === 'upload' ? <Loader2 size={14} className="animate-spin" aria-hidden /> : <ImagePlus size={14} aria-hidden />}
          {t(busy === 'upload' ? 'skills.author.iconUploading' : 'skills.author.iconUpload')}
        </button>
        {iconUrl && (
          <button
            type="button"
            disabled={pending}
            onClick={() => void onRemove()}
            className="inline-flex min-h-9 items-center gap-2 rounded-lg px-3 text-sm text-[color:var(--status-danger-text)] hover:bg-ide-hover disabled:opacity-50"
          >
            {busy === 'remove' ? <Loader2 size={14} className="animate-spin" aria-hidden /> : <Trash2 size={14} aria-hidden />}
            {t('skills.author.iconRemove')}
          </button>
        )}
      </div>
      <label className="block text-xs text-ide-muted">
        {t('skills.author.iconUrlLabel')}
        <textarea
          value={draft}
          disabled={pending}
          onChange={(event) => { setDraft(event.target.value); setError(null); setSaved(false) }}
          placeholder={t('skills.author.iconUrlPlaceholder')}
          className="mt-1 w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm leading-relaxed text-ide-text"
          rows={2}
        />
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={pending || !draft.trim()}
          onClick={() => void onSave()}
          className="inline-flex min-h-9 items-center gap-2 rounded-lg bg-ide-active px-3 text-sm font-semibold text-ide-text disabled:opacity-50"
        >
          {busy === 'save' ? <Loader2 size={14} className="animate-spin" aria-hidden /> : null}
          {t(busy === 'save' ? 'skills.author.iconSaving' : 'skills.author.iconSave')}
        </button>
        {saved && <span role="status" className="text-xs text-ide-muted">{t('skills.author.iconSaved')}</span>}
        {errorText && <span role="alert" className="text-xs text-[color:var(--status-danger-text)]">{errorText}</span>}
      </div>
    </section>
  )
}
