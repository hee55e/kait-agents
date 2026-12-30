import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import clsx from 'clsx'
import {
  Check,
  CircleOff,
  Film,
  ImageIcon,
  Loader2,
  RotateCcw,
  Upload,
  type LucideIcon,
} from 'lucide-react'

import AmbientLightingSection from './AmbientLightingSection'
import apiClient from '../../api/client'
import { useTranslation, type TranslationKey } from '../../locales'
import type { StoreState } from '../../stores/useStore'
import { resolveGalleryUploadAssetUrl } from '../../utils/galleryUploadUrl'

type BackgroundType = StoreState['backgroundType']

interface CustomBackgroundSectionProps {
  backgroundType: StoreState['backgroundType']
  setBackgroundType: StoreState['setBackgroundType']
  backgroundUrl: StoreState['backgroundUrl']
  setBackgroundUrl: StoreState['setBackgroundUrl']
  backgroundOpacity: StoreState['backgroundOpacity']
  setBackgroundOpacity: StoreState['setBackgroundOpacity']
  backgroundBrightness: StoreState['backgroundBrightness']
  setBackgroundBrightness: StoreState['setBackgroundBrightness']
  backgroundBlur: StoreState['backgroundBlur']
  setBackgroundBlur: StoreState['setBackgroundBlur']
  onError: (message: string | null) => void
  onSuccess: (message: string | null) => void
  containerClassName?: string
  optionGridClassName: string
}

interface BackgroundOption {
  type: BackgroundType
  titleKey: TranslationKey
  descriptionKey: TranslationKey
  icon: LucideIcon
}

type CustomBackgroundTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const backgroundKey = (suffix: string): TranslationKey => `settings.customBackground.${suffix}` as TranslationKey

const CUSTOM_BACKGROUND_OPTIONS: BackgroundOption[] = [
  {
    type: 'none',
    titleKey: backgroundKey('options.none.title'),
    descriptionKey: backgroundKey('options.none.description'),
    icon: CircleOff,
  },
  {
    type: 'image',
    titleKey: backgroundKey('options.image.title'),
    descriptionKey: backgroundKey('options.image.description'),
    icon: ImageIcon,
  },
  {
    type: 'video',
    titleKey: backgroundKey('options.video.title'),
    descriptionKey: backgroundKey('options.video.description'),
    icon: Film,
  },
]

function inferBackgroundAssetKind(file: File): Exclude<BackgroundType, 'none'> | null {
  const mime = (file.type || '').toLowerCase()
  const filename = (file.name || '').toLowerCase()

  if (mime.startsWith('image/')) return 'image'
  if (mime.startsWith('video/')) return 'video'

  if (/\.(png|jpe?g|gif|webp|bmp|avif)$/i.test(filename)) return 'image'
  if (/\.(mp4|mov|webm|m4v|avi|mkv)$/i.test(filename)) return 'video'

  return null
}

function resolveBackgroundSourceLabel(url: string, t: CustomBackgroundTranslator): string {
  const trimmed = url.trim()
  if (!trimmed) return t(backgroundKey('source.none'))
  if (trimmed.startsWith('/')) return t(backgroundKey('source.localAsset'))
  if (trimmed.startsWith('blob:')) return t(backgroundKey('source.localPreview'))
  if (trimmed.startsWith('data:')) return t(backgroundKey('source.inlineData'))

  try {
    const parsed = new URL(trimmed)
    return parsed.host || t(backgroundKey('source.remoteAsset'))
  } catch {
    return t(backgroundKey('source.customPath'))
  }
}

export default function CustomBackgroundSection({
  backgroundType,
  setBackgroundType,
  backgroundUrl,
  setBackgroundUrl,
  backgroundOpacity,
  setBackgroundOpacity,
  backgroundBrightness,
  setBackgroundBrightness,
  backgroundBlur,
  setBackgroundBlur,
  onError,
  onSuccess,
  containerClassName,
  optionGridClassName,
}: CustomBackgroundSectionProps) {
  const { t } = useTranslation()
  const backgroundFileInputRef = useRef<HTMLInputElement>(null)
  const successTimerRef = useRef<number | null>(null)
  const [backgroundUploading, setBackgroundUploading] = useState(false)

  const trimmedBackgroundUrl = backgroundUrl.trim()
  const hasRenderableBackground = backgroundType !== 'none' && trimmedBackgroundUrl.length > 0
  const backgroundSourceLabel = useMemo(
    () => resolveBackgroundSourceLabel(trimmedBackgroundUrl, t),
    [trimmedBackgroundUrl, t]
  )

  useEffect(() => {
    return () => {
      if (successTimerRef.current !== null) {
        window.clearTimeout(successTimerRef.current)
      }
    }
  }, [])

  const commitSuccess = useCallback((message: string) => {
    onSuccess(message)
    if (successTimerRef.current !== null) {
      window.clearTimeout(successTimerRef.current)
    }
    successTimerRef.current = window.setTimeout(() => {
      onSuccess(null)
      successTimerRef.current = null
    }, 2200)
  }, [onSuccess])

  const handleOpenPicker = useCallback(() => {
    onError(null)
    onSuccess(null)

    const input = backgroundFileInputRef.current
    if (!input) {
      onError(t(backgroundKey('errors.pickerUnavailable')))
      return
    }

    input.click()
  }, [onError, onSuccess, t])

  const handleBackgroundFileSelect = useCallback(async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    if (!file) return

    const assetKind = inferBackgroundAssetKind(file)
    if (!assetKind) {
      onError(t(backgroundKey('errors.unsupportedFile')))
      event.target.value = ''
      return
    }

    if (backgroundType !== 'none' && assetKind !== backgroundType) {
      onError(
        backgroundType === 'video'
          ? t(backgroundKey('errors.videoOnly'))
          : t(backgroundKey('errors.imageOnly'))
      )
      event.target.value = ''
      return
    }

    try {
      setBackgroundUploading(true)
      onError(null)
      onSuccess(null)

      const result = await apiClient.uploadGalleryMedia(file, file.name)
      const resolvedAssetUrl = resolveGalleryUploadAssetUrl(result)
      if (!resolvedAssetUrl) {
        onError(t(backgroundKey('errors.missingUploadUrl')))
        return
      }

      setBackgroundUrl(resolvedAssetUrl)
      if (backgroundType !== assetKind) {
        setBackgroundType(assetKind)
      }
      commitSuccess(t(backgroundKey('success.uploaded')))
    } catch (error) {
      console.error('Background upload error:', error)
      onError(t(backgroundKey('errors.uploadFailed')))
    } finally {
      setBackgroundUploading(false)
      event.target.value = ''
    }
  }, [backgroundType, commitSuccess, onError, onSuccess, setBackgroundType, setBackgroundUrl, t])

  const handleClearBackground = useCallback(() => {
    onError(null)
    onSuccess(null)
    setBackgroundUrl('')
    setBackgroundType('none')
    commitSuccess(t(backgroundKey('success.cleared')))
  }, [commitSuccess, onError, onSuccess, setBackgroundType, setBackgroundUrl, t])

  return (
    <div className={clsx('space-y-4', containerClassName)}>
      <input
        ref={backgroundFileInputRef}
        type="file"
        accept={backgroundType === 'video' ? 'video/*' : 'image/*'}
        onChange={handleBackgroundFileSelect}
        className="hidden"
        data-testid="custom-background-file-input"
      />

      <h3 className="text-sm font-medium text-ide-text">{t(backgroundKey('title'))}</h3>
      <p className="text-xs text-ide-muted">{t(backgroundKey('subtitle'))}</p>

      <AmbientLightingSection />

      <div className={optionGridClassName}>
        {CUSTOM_BACKGROUND_OPTIONS.map(({ type, titleKey, descriptionKey, icon: Icon }) => (
          <button
            key={type}
            type="button"
            onClick={() => setBackgroundType(type)}
            className={clsx(
              'settings-option-card min-w-0 p-4 text-left',
              backgroundType === type && 'settings-option-card--active'
            )}
          >
            <div className="mb-2 flex min-w-0 items-start gap-3">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-ide-border/70">
                <Icon size={16} />
              </div>
              <div className="min-w-0 break-words text-[15px] font-medium leading-6 text-ide-text">
                {t(titleKey)}
              </div>
            </div>
            <p className="break-words text-xs leading-5 text-ide-muted">
              {t(descriptionKey)}
            </p>
          </button>
        ))}
      </div>

      <div className="settings-background-workbench">
        <div className="settings-background-preview-panel">
          <div className="settings-background-preview-frame">
            {hasRenderableBackground ? (
              <>
                <div
                  className="absolute inset-0"
                  style={{
                    opacity: backgroundOpacity,
                    filter: `brightness(${backgroundBrightness}) blur(${backgroundBlur}px)`,
                  }}
                >
                  {backgroundType === 'video' ? (
                    <video
                      key={trimmedBackgroundUrl}
                      src={trimmedBackgroundUrl}
                      autoPlay
                      muted
                      loop
                      playsInline
                      className="h-full w-full object-cover"
                      aria-label={t(backgroundKey('preview.videoAria'))}
                    />
                  ) : (
                    <img
                      src={trimmedBackgroundUrl}
                      alt={t(backgroundKey('preview.imageAlt'))}
                      className="h-full w-full object-cover"
                    />
                  )}
                </div>
                <div className="settings-background-preview-shade" />
              </>
            ) : (
              <div className="absolute inset-0 bg-[radial-gradient(circle_at_top,color-mix(in_srgb,var(--accent-primary)_18%,transparent)_0%,transparent_58%),linear-gradient(180deg,color-mix(in_srgb,var(--panel-bg-elevated)_88%,transparent)_0%,color-mix(in_srgb,var(--panel-bg)_96%,transparent)_100%)]" />
            )}

            <div className="settings-background-preview-content">
              <div className="flex flex-wrap gap-2">
                <span className="settings-inline-chip settings-background-chip px-2.5 py-1 text-[11px] font-semibold">
                  {backgroundType === 'none' ? t(backgroundKey('options.none.title')) : backgroundType === 'video' ? t(backgroundKey('preview.videoBadge')) : t(backgroundKey('preview.imageBadge'))}
                </span>
                <span
                  className={clsx(
                    'settings-inline-chip settings-background-chip px-2.5 py-1 text-[11px] font-semibold',
                    hasRenderableBackground && 'settings-inline-chip--active'
                  )}
                >
                  {hasRenderableBackground ? t(backgroundKey('preview.applied')) : t(backgroundKey('preview.waitingForSource'))}
                </span>
                <span className="settings-inline-chip settings-background-chip px-2.5 py-1 text-[11px] font-semibold">
                  {backgroundUploading ? t(backgroundKey('states.uploading')) : backgroundSourceLabel}
                </span>
              </div>

              {hasRenderableBackground ? (
                <div className="settings-background-sample">
                  <div className="settings-background-sample__label">
                    {t(backgroundKey('preview.currentSource'))}
                  </div>
                  <div className="settings-background-sample__value">
                    {trimmedBackgroundUrl}
                  </div>
                </div>
              ) : (
                <div className="settings-background-sample settings-background-sample--empty">
                  <div className="text-sm font-semibold text-ide-text">
                    {t(backgroundKey('preview.emptyTitle'))}
                  </div>
                  <p className="mt-1 text-xs leading-5 text-ide-muted">
                    {t(backgroundKey('preview.emptyDescription'))}
                  </p>
                </div>
              )}
            </div>
          </div>

          {backgroundType !== 'none' && (
            <div className="settings-background-source-rail">
              <div className="field min-w-0 flex-1">
                <label className="field-label">{t(backgroundKey('actions.urlOrUpload'))}</label>
                <div className="settings-background-source-actions">
                  <input
                    type="text"
                    value={backgroundUrl}
                    onChange={(event) => setBackgroundUrl(event.target.value)}
                    placeholder={backgroundType === 'video' ? 'https://.../video.mp4' : 'https://.../image.jpg'}
                    className="input settings-background-source-input flex-1 font-mono text-[12px]"
                    spellCheck={false}
                  />
                  <button
                    type="button"
                    onClick={handleOpenPicker}
                    disabled={backgroundUploading}
                    className="settings-action-btn inline-flex min-w-[118px] items-center justify-center gap-2 px-4 py-2.5 text-xs font-medium disabled:cursor-not-allowed disabled:opacity-60"
                    aria-label={t(backgroundKey('actions.uploadAria'))}
                  >
                    {backgroundUploading ? (
                      <>
                        <Loader2 size={14} className="animate-spin" />
                        {t(backgroundKey('states.uploading'))}
                      </>
                    ) : (
                      <>
                        <Upload size={14} />
                        {t(backgroundKey('actions.chooseFile'))}
                      </>
                    )}
                  </button>
                </div>
                <p className="mt-1 text-[11px] leading-5 text-ide-muted">
                  {backgroundType === 'video'
                    ? t(backgroundKey('help.video'))
                    : t(backgroundKey('help.image'))}
                </p>
              </div>
            </div>
          )}
        </div>

        <aside className="settings-background-inspector">
          <div className="settings-background-inspector__header">
            <div className="flex min-w-0 items-center gap-2">
              <Check size={14} className="text-ide-accent" />
              <div className="min-w-0 text-xs font-semibold text-ide-text">{t(backgroundKey('status.title'))}</div>
            </div>
            <span className="settings-inline-chip px-2 py-0.5 text-[10px] font-semibold">
              {hasRenderableBackground ? t(backgroundKey('preview.applied')) : t(backgroundKey('preview.waitingForSource'))}
            </span>
          </div>

          <dl className="settings-background-meta-list">
            <div>
              <dt>{t(backgroundKey('controls.opacity'))}</dt>
              <dd>{Math.round(backgroundOpacity * 100)}%</dd>
            </div>
            <div>
              <dt>{t(backgroundKey('controls.brightness'))}</dt>
              <dd>{Math.round(backgroundBrightness * 100)}%</dd>
            </div>
            <div>
              <dt>{t(backgroundKey('controls.blur'))}</dt>
              <dd>{backgroundBlur}px</dd>
            </div>
            <div>
              <dt>{t(backgroundKey('status.sourceType'))}</dt>
              <dd className="settings-background-meta-value--wrap">{backgroundSourceLabel}</dd>
            </div>
            <div>
              <dt>{t(backgroundKey('status.currentUrl'))}</dt>
              <dd className="settings-background-meta-value--wrap settings-background-meta-value--mono">
                {trimmedBackgroundUrl || t(backgroundKey('status.noSelectedBackground'))}
              </dd>
            </div>
          </dl>

          {backgroundType !== 'none' && (
            <div className="settings-background-adjustments">
              <div className="settings-background-adjustments__title">{t(backgroundKey('status.adjustments'))}</div>

              <div className="settings-background-slider">
                <div className="flex items-center justify-between gap-3">
                  <label className="text-xs font-medium text-ide-text">{t(backgroundKey('controls.opacity'))}</label>
                  <span className="text-[10px] font-semibold text-ide-muted">{Math.round(backgroundOpacity * 100)}%</span>
                </div>
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.01}
                  value={backgroundOpacity}
                  onChange={(event) => setBackgroundOpacity(parseFloat(event.target.value))}
                  className="settings-range-track h-2 w-full cursor-pointer appearance-none rounded-full"
                  style={{ accentColor: 'var(--accent-primary)' }}
                />
              </div>

              <div className="settings-background-slider">
                <div className="flex items-center justify-between gap-3">
                  <label className="text-xs font-medium text-ide-text">{t(backgroundKey('controls.brightness'))}</label>
                  <span className="text-[10px] font-semibold text-ide-muted">{Math.round(backgroundBrightness * 100)}%</span>
                </div>
                <input
                  type="range"
                  min={0}
                  max={2}
                  step={0.01}
                  value={backgroundBrightness}
                  onChange={(event) => setBackgroundBrightness(parseFloat(event.target.value))}
                  className="settings-range-track h-2 w-full cursor-pointer appearance-none rounded-full"
                  style={{ accentColor: 'var(--accent-primary)' }}
                />
              </div>

              <div className="settings-background-slider">
                <div className="flex items-center justify-between gap-3">
                  <label className="text-xs font-medium text-ide-text">{t(backgroundKey('controls.blurWithHint'))}</label>
                  <span className="text-[10px] font-semibold text-ide-muted">{backgroundBlur}px</span>
                </div>
                <input
                  type="range"
                  min={0}
                  max={40}
                  step={1}
                  value={backgroundBlur}
                  onChange={(event) => setBackgroundBlur(parseInt(event.target.value, 10))}
                  className="settings-range-track h-2 w-full cursor-pointer appearance-none rounded-full"
                  style={{ accentColor: 'var(--accent-primary)' }}
                />
              </div>
            </div>
          )}

          {(backgroundType !== 'none' || trimmedBackgroundUrl) && (
            <button
              type="button"
              onClick={handleClearBackground}
              className="settings-action-btn settings-background-clear-btn inline-flex w-full items-center justify-center gap-2 px-4 py-2.5 text-xs font-medium"
            >
              <RotateCcw size={14} />
              {t(backgroundKey('actions.clear'))}
            </button>
          )}
        </aside>
      </div>
    </div>
  )
}
