import clsx from 'clsx'
import { ArrowUp, Camera, Image, Mic, MicOff, Paperclip, Plus, X } from 'lucide-react'
import {
  memo,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type ChangeEvent,
  type RefObject,
  type ClipboardEvent,
  type KeyboardEvent,
} from 'react'

import { useBufferedControlledInput } from '../useBufferedControlledInput'
import { useTranslation } from '../../../locales'
import type { Attachment } from '../core/types'
import ViewportAttachmentChip, {
  isAttachmentEnabled,
  isViewportContextAttachment,
} from '../ViewportAttachmentChip'
import ComposerAttachmentStrip from '../ComposerAttachmentStrip'
import { isImeComposing } from '../../../utils/ime'
import { markTransientFilePickerIntent } from '../core/helpers/filePickerLifecycle'
import {
  isAttachmentTransportMaterializationBlocking,
  isReferenceUploadBlocking,
} from '../core/helpers/localAttachments'

interface ChatMiniVoiceControls {
  isSupported?: boolean
  isVoiceMode?: boolean
  isListening?: boolean
  isSpeaking?: boolean

  isProcessing?: boolean
  toggleListening: () => void
  toggleVoiceMode: () => void
}

export interface ChatMiniComposerProps {
  input: string
  setInput: (next: string) => void
  inputScopeKey?: string
  attachments: Attachment[]
  liveViewportAttachment?: Attachment | null
  onToggleLiveViewportAttachment?: () => void
  onRemoveAttachment?: (index: number) => void
  canStop?: boolean
  embedded: boolean
  mobileFullscreen: boolean
  voice?: ChatMiniVoiceControls | null
  onSendText: (text: string) => void | Promise<void>
  onStop: () => void
  onBeforeOpenAttachmentPicker?: (nextInput: string) => void | Promise<void>
  onFileSelect: (event: ChangeEvent<HTMLInputElement>) => void | Promise<void>
  onPasteFiles: (files: File[]) => void | Promise<void>
}

const MINI_MOBILE_TEXTAREA_MIN_HEIGHT = 32
const MINI_MOBILE_TEXTAREA_MAX_HEIGHT = 120

function ChatMiniComposer({
  input,
  setInput,
  inputScopeKey,
  attachments,
  liveViewportAttachment = null,
  onToggleLiveViewportAttachment,
  onRemoveAttachment,
  canStop = false,
  embedded,
  mobileFullscreen,
  voice,
  onSendText,
  onStop,
  onBeforeOpenAttachmentPicker,
  onFileSelect,
  onPasteFiles,
}: ChatMiniComposerProps) {
  const { t } = useTranslation()
  const imageInputRef = useRef<HTMLInputElement>(null)
  const cameraInputRef = useRef<HTMLInputElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const mobileTextareaRef = useRef<HTMLTextAreaElement>(null)
  const mobileActionRef = useRef<{ timestamp: number; kind: 'send' | 'stop' } | null>(null)
  const suppressNextBlurCommitRef = useRef(false)
  const [mobileAttachmentsExpanded, setMobileAttachmentsExpanded] = useState(false)
  const [mobileComposerFocused, setMobileComposerFocused] = useState(false)
  const [mobileTextareaExpanded, setMobileTextareaExpanded] = useState(false)

  const mobileAttachmentMenuId = useId()
  const {
    bufferedValue,
    setBufferedValue,
    clearBufferedValue,
    flushBufferedValue,
    beginComposition,
    endComposition,
  } = useBufferedControlledInput({
    value: input,
    onCommit: setInput,
    debounceMs: 30,
    scopeKey: inputScopeKey,
  })

  const enabledAttachmentCount = attachments.filter(
    (attachment) => !isViewportContextAttachment(attachment) && isAttachmentEnabled(attachment)
  ).length + (liveViewportAttachment && isAttachmentEnabled(liveViewportAttachment) ? 1 : 0)

  const hasBlockingReferenceAttachment = attachments.some((attachment) => (
    isAttachmentEnabled(attachment) && isReferenceUploadBlocking(attachment)
  ))
  const hasBlockingTransportMaterialization = attachments.some((attachment) => (
    !isViewportContextAttachment(attachment)
    && isAttachmentEnabled(attachment)
    && isAttachmentTransportMaterializationBlocking(attachment)
  ))

  const canSend = !hasBlockingReferenceAttachment && !hasBlockingTransportMaterialization && Boolean(bufferedValue.trim() || enabledAttachmentCount > 0)
  const voiceCaptureUnsupported = voice?.isSupported === false
  const voiceButtonTitle = voiceCaptureUnsupported && !voice?.isVoiceMode
    ? t('chatInput.voiceCaptureUnavailable')
    : voice?.isListening
      ? t('chatInput.stopRecording')
      : (voice?.isSpeaking || voice?.isProcessing)
        ? t('chatInput.interruptAndSpeak')
        : voice?.isVoiceMode
          ? voiceCaptureUnsupported ? t('chatInput.turnOffVoiceMode') : t('chatInput.voiceModeActive')
          : t('chatInput.turnOnVoiceMode')

  useEffect(() => {
    if (!mobileFullscreen) return
    const textarea = mobileTextareaRef.current
    if (!textarea) return

    textarea.style.height = '0px'
    if (!bufferedValue.trim()) {
      textarea.style.height = `${MINI_MOBILE_TEXTAREA_MIN_HEIGHT}px`
      setMobileTextareaExpanded(false)
      return
    }
    const nextHeight = Math.min(textarea.scrollHeight, MINI_MOBILE_TEXTAREA_MAX_HEIGHT)
    const resolvedHeight = Math.max(nextHeight, MINI_MOBILE_TEXTAREA_MIN_HEIGHT)
    textarea.style.height = `${resolvedHeight}px`
    setMobileTextareaExpanded(resolvedHeight > MINI_MOBILE_TEXTAREA_MIN_HEIGHT + 8)
  }, [bufferedValue, mobileFullscreen])

  const runMobileAction = useCallback((kind: 'send' | 'stop', action: () => void) => {
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const previousAction = mobileActionRef.current
    if (
      previousAction &&
      previousAction.kind === kind &&
      now - previousAction.timestamp < 320
    ) {
      return
    }
    mobileActionRef.current = { timestamp: now, kind }
    action()
  }, [])

  const submitBufferedInput = useCallback(() => {
    if (!canSend) return
    const textToSend = bufferedValue
    clearBufferedValue({ commit: true })
    void Promise.resolve(onSendText(textToSend))
  }, [bufferedValue, canSend, clearBufferedValue, onSendText])

  const handleInputChange = useCallback((event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    setBufferedValue(event.target.value)
  }, [setBufferedValue])

  const suppressUpcomingBlurCommit = useCallback(() => {
    suppressNextBlurCommitRef.current = true
    queueMicrotask(() => {
      suppressNextBlurCommitRef.current = false
    })
  }, [])

  const openInputPicker = useCallback(async (inputRef: RefObject<HTMLInputElement | null>) => {
    if (!inputRef.current) return
    const nextInput = bufferedValue
    flushBufferedValue()
    if (nextInput !== input) {
      setInput(nextInput)
    }
    await Promise.resolve(onBeforeOpenAttachmentPicker?.(nextInput))
    markTransientFilePickerIntent()
    inputRef.current.click()
  }, [bufferedValue, flushBufferedValue, input, onBeforeOpenAttachmentPicker, setInput])

  const handlePaste = useCallback((event: ClipboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    const clipboardFiles = Array.from(event.clipboardData?.items || [])
      .map((item) => (item.kind === 'file' ? item.getAsFile() : null))
      .filter((file): file is File => Boolean(file))

    if (clipboardFiles.length === 0) return
    event.preventDefault()
    void Promise.resolve(onPasteFiles(clipboardFiles))
  }, [onPasteFiles])

  const handleKeyDown = useCallback((event: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    if (isImeComposing(event)) return

    if (mobileFullscreen) {
      if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
        event.preventDefault()
        submitBufferedInput()
      }
      return
    }

    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      submitBufferedInput()
    }
  }, [mobileFullscreen, submitBufferedInput])

  const handleVoiceButtonClick = useCallback(() => {
    if (!voice) return
    if (!voice.isVoiceMode) {
      voice.toggleVoiceMode()
      return
    }
    if (voiceCaptureUnsupported) {
      voice.toggleVoiceMode()
      return
    }
    voice.toggleListening()
  }, [voice, voiceCaptureUnsupported])

  if (mobileFullscreen) {
    return (
      <div
        className={clsx(
          'chat-mini-mobile-composer chat-mini-tone-composer',
          (mobileComposerFocused || mobileTextareaExpanded || mobileAttachmentsExpanded || attachments.length > 0) && 'chat-mini-mobile-composer--expanded'
        )}
        onPointerDownCapture={suppressUpcomingBlurCommit}
      >
        {attachments.length > 0 ? (
          <ComposerAttachmentStrip
            items={attachments.map((attachment, index) => ({ attachment, index }))}
            liveViewportAttachment={liveViewportAttachment}
            onRemoveAttachment={onRemoveAttachment}
            className="chat-input-attachment-strip--mini-mobile"
          />
        ) : null}

        <input
          ref={imageInputRef}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={onFileSelect}
        />
        <input
          ref={cameraInputRef}
          type="file"
          accept="image/*"
          capture="environment"
          className="hidden"
          onChange={onFileSelect}
        />
        <input
          ref={fileInputRef}
          type="file"
          multiple
          className="hidden"
          onChange={onFileSelect}
        />

        <div
          id={mobileAttachmentMenuId}
          role="group"
          aria-label={t('chatInput.attachmentOptions')}
          hidden={!mobileAttachmentsExpanded}
          className={clsx(
            'chat-mini-mobile-attachment-menu mb-1.5 flex min-w-0 items-center gap-1 overflow-x-auto rounded-[14px] px-1 py-1',
            !mobileAttachmentsExpanded && 'hidden'
          )}
        >
          <button
            type="button"
            onClick={() => { void openInputPicker(imageInputRef) }}
            className="chat-mini-mobile-secondary-button shrink-0"
            aria-label={t('chatInput.attachImage')}
            title={t('chatInput.attachImage')}
          >
            <Image size={17} aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => { void openInputPicker(cameraInputRef) }}
            className="chat-mini-mobile-secondary-button shrink-0"
            aria-label={t('chatInput.takePhoto')}
            title={t('chatInput.takePhoto')}
          >
            <Camera size={17} aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => { void openInputPicker(fileInputRef) }}
            className="chat-mini-mobile-secondary-button shrink-0"
            aria-label={t('chatInput.attachFile')}
            title={t('chatInput.attachFile')}
          >
            <Paperclip size={17} aria-hidden="true" />
          </button>

          {liveViewportAttachment ? (
            <ViewportAttachmentChip
              attachment={liveViewportAttachment}
              onToggle={onToggleLiveViewportAttachment}
              size="compact"
              className="min-w-0 max-w-full"
            />
          ) : null}
        </div>

        <div className="chat-mini-composer-row flex min-w-0 items-end gap-1">
          <button
            type="button"
            onClick={() => setMobileAttachmentsExpanded((expanded) => !expanded)}
            className={clsx(
              'chat-mini-mobile-secondary-button chat-mini-mobile-add-button shrink-0',
              mobileAttachmentsExpanded && 'text-ide-accent'
            )}
            aria-label={t('chatInput.addAttachment')}
            title={t('chatInput.addAttachment')}
            aria-expanded={mobileAttachmentsExpanded}
            aria-controls={mobileAttachmentMenuId}
          >
            <Plus size={19} aria-hidden="true" />
          </button>

          <textarea
            ref={mobileTextareaRef}
            value={bufferedValue}
            onChange={handleInputChange}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            onCompositionStart={beginComposition}
            onCompositionEnd={(event) => endComposition(event.currentTarget.value)}
            onFocus={() => setMobileComposerFocused(true)}
            onBlur={() => {
              if (suppressNextBlurCommitRef.current) {
                suppressNextBlurCommitRef.current = false
                return
              }
              setMobileComposerFocused(false)
              flushBufferedValue()
            }}
            placeholder={t('chatInput.miniPlaceholder')}
            rows={1}
            className="chat-composer-input-element chat-mini-mobile-textarea min-w-0 flex-1 self-center resize-none bg-transparent px-1 py-[5px] text-base leading-[1.4] text-ide-text placeholder-ide-muted"
            style={{
              height: `${MINI_MOBILE_TEXTAREA_MIN_HEIGHT}px`,
              backgroundColor: 'transparent',
            }}
          />

          {voice && (
            <button
              type="button"
              onClick={handleVoiceButtonClick}
              className={clsx(
                'chat-mini-mobile-secondary-button chat-mini-mobile-voice-button shrink-0',
                voice.isListening ? 'is-listening text-status-error' :
                  voice.isSpeaking || voice.isVoiceMode ? 'is-active text-ide-accent' :
                    voiceCaptureUnsupported ? 'text-amber-400' : 'text-ide-muted'
              )}
              title={voiceButtonTitle}
              aria-pressed={Boolean(voice.isVoiceMode)}
            >
              {voice.isListening ? <MicOff size={17} /> : <Mic size={17} />}
            </button>
          )}

          {canStop && (
            <button
              type="button"
              onClick={() => runMobileAction('stop', onStop)}
              onTouchEnd={(event) => {
                event.preventDefault()
                runMobileAction('stop', onStop)
              }}
              className="chat-mini-mobile-action-button relative z-[1] shrink-0 flex items-center justify-center rounded-[15px] text-ide-error"
              aria-label={t('chatInput.stopResponse')}
              title={t('chatInput.stopResponse')}
            >
              <X size={18} />
            </button>
          )}

          <button
            type="button"
            onClick={() => runMobileAction('send', submitBufferedInput)}
            onTouchEnd={(event) => {
              event.preventDefault()
              if (!canSend) return
              runMobileAction('send', submitBufferedInput)
            }}
            disabled={!canSend}
            className={clsx(
              'chat-send-button chat-mini-mobile-send-button relative z-[1] shrink-0 rounded-[15px]',
              canSend
                ? 'chat-send-button--ready text-ide-bg'
                : 'chat-send-button--disabled'
            )}
            aria-label={t('chat.send')}
            title={t('chat.send')}
          >
            <ArrowUp size={18} className="chat-send-button__icon" />
          </button>
        </div>
      </div>
    )
  }

  return (
    <div
      className={clsx(
        'chat-mini-inline-composer flex items-center gap-1.5 rounded-[20px] px-2 py-1.5',
        embedded ? 'chat-mini-inline-composer--embedded' : 'chat-mini-inline-composer--floating'
      )}
      onPointerDownCapture={suppressUpcomingBlurCommit}
    >
      <button
        type="button"
        onClick={() => openInputPicker(imageInputRef)}
        title={t('chatInput.attachImage')}
        aria-label={t('chatInput.attachImage')}
        className="btn-icon-sm"
      >
        <Image size={16} className="text-ide-muted" />
      </button>
      <input
        ref={imageInputRef}
        type="file"
        multiple
        accept="image/*"
        className="hidden"
        onChange={onFileSelect}
      />

      <button
        type="button"
        onClick={() => openInputPicker(fileInputRef)}
        title={t('chatInput.attachFile')}
        aria-label={t('chatInput.attachFile')}
        className="btn-icon-sm"
      >
        <Paperclip size={16} className="text-ide-muted" />
      </button>
      <input
        ref={fileInputRef}
        type="file"
        multiple
        className="hidden"
        onChange={onFileSelect}
      />

      {attachments.length > 0 ? (
        <ComposerAttachmentStrip
          items={attachments.map((attachment, index) => ({ attachment, index }))}
          liveViewportAttachment={liveViewportAttachment}
          onRemoveAttachment={onRemoveAttachment}
          className="chat-input-attachment-strip--mini-inline"
        />
      ) : null}

      <input
        type="text"
        value={bufferedValue}
        onChange={handleInputChange}
        onKeyDown={handleKeyDown}
        onPaste={handlePaste}
        onCompositionStart={beginComposition}
        onCompositionEnd={(event) => endComposition(event.currentTarget.value)}
        onBlur={() => {
          if (suppressNextBlurCommitRef.current) {
            suppressNextBlurCommitRef.current = false
            return
          }
          flushBufferedValue()
        }}
        placeholder={t('chatInput.miniPlaceholder')}
        className="chat-composer-input-element chat-mini-inline-input flex-1 min-w-0 bg-transparent text-sm text-ide-text placeholder-ide-muted"
        style={{
          backgroundColor: 'transparent',
        }}
      />

      {voice && (
        <button
          type="button"
          onClick={handleVoiceButtonClick}
          className={clsx(
            'btn-icon-sm',
            voice.isListening ? 'text-status-error' :
              voice.isSpeaking || voice.isVoiceMode ? 'text-ide-accent' :
                voiceCaptureUnsupported ? 'text-amber-400' : 'text-ide-muted'
          )}
          title={voiceButtonTitle}
          aria-pressed={Boolean(voice.isVoiceMode)}
        >
          {voice.isListening ? <MicOff size={16} /> : <Mic size={16} />}
        </button>
      )}

      {canStop && (
        <button
          type="button"
          onClick={onStop}
          className="w-7 h-7 flex items-center justify-center rounded-full text-ide-error"
          aria-label={t('chatInput.stopResponse')}
          title={t('chatInput.stopResponse')}
        >
          <X size={16} />
        </button>
      )}

      <button
        type="button"
        onClick={submitBufferedInput}
        disabled={!canSend}
        className={clsx(
          'chat-send-button chat-send-button--mini',
          canSend
            ? 'chat-send-button--ready text-ide-bg'
            : 'chat-send-button--disabled'
        )}
        aria-label={t('chat.send')}
        title={t('chat.send')}
      >
        <ArrowUp size={14} className="chat-send-button__icon" />
      </button>
    </div>
  )
}

export default memo(ChatMiniComposer)
