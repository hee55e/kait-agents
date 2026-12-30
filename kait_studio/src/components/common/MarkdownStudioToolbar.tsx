import clsx from 'clsx'
import {
  Bold,
  Code,
  Edit3,
  Eye,
  FileText,
  Hash,
  Italic,
  Link2,
  List,
  ListOrdered,
  Palette,
} from 'lucide-react'
import type { MarkdownStudioMode } from './MarkdownStudio'

/**
 * MarkdownStudio 툴바 — 순수 표현 계층.
 *
 * 책임: 모드 전환 버튼 / 포맷 삽입 버튼 / 스타일 프로필 진입점의 렌더링만 담당한다.
 * 부모(MarkdownStudio)는 상태·측정·자동완성·선택 복원을 소유하고, 이 컴포넌트는
 * 값과 콜백만 받아 그린다. DOM 계약(data-markdown-studio-*)은 테스트와 CSS가
 * 직접 의존하므로 이동해도 속성 이름·중첩 구조를 바꾸지 않는다.
 */
export interface MarkdownStudioToolbarProps {
  isCompactLayout: boolean
  denseDesktopToolbar: boolean
  isEmbeddedSurface: boolean
  collapseDesktopFormatToolbar: boolean
  effectiveMode: MarkdownStudioMode
  allowCustomProfileManager: boolean
  activeProfile: { name: string } | null
  activateEditMode: (mode: MarkdownStudioMode) => void
  insertMarkdown: (prefix: string, suffix?: string) => void
  setCustomProfileModalOpen: (open: boolean) => void
}

function MarkdownStudioToolbar({
  isCompactLayout,
  denseDesktopToolbar,
  isEmbeddedSurface,
  collapseDesktopFormatToolbar,
  effectiveMode,
  allowCustomProfileManager,
  activeProfile,
  activateEditMode,
  insertMarkdown,
  setCustomProfileModalOpen,
}: MarkdownStudioToolbarProps) {
  const compactModeActionClass = clsx(
    'inline-flex h-8 items-center justify-center gap-1 px-2.5 text-xs font-medium text-ide-muted transition-colors',
    isEmbeddedSurface
      ? 'rounded-lg border border-transparent hover:text-ide-text'
      : 'rounded-xl border border-ide-border/70 bg-ide-bg/70 hover:border-ide-accent/30 hover:text-ide-text'
  )
  const compactFormatActionClass = clsx(
    'inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ide-muted transition-colors hover:text-ide-text',
    !isEmbeddedSurface && 'border border-ide-border/70 bg-ide-bg/70 hover:border-ide-accent/30'
  )
  const compactStyleActionClass = 'inline-flex h-9 items-center gap-1.5 rounded-lg border border-ide-border/70 bg-ide-bg/70 px-3 text-xs font-medium text-ide-muted transition-colors hover:border-ide-accent/30 hover:text-ide-text shrink-0'
  const desktopToolbarGroupClass = clsx(
    'flex items-center gap-1',
    !isEmbeddedSurface && 'rounded-2xl border border-ide-border/55',
    denseDesktopToolbar ? 'px-1 py-0.5' : 'px-1.5 py-1'
  )
  const desktopModeButtonClass = clsx(
    'inline-flex items-center gap-1.5 font-medium transition-colors',
    denseDesktopToolbar ? 'h-8 rounded-lg px-2.5 text-xs' : 'h-9 rounded-xl px-3 text-sm'
  )
  const desktopFormatButtonClass = clsx(
    'text-ide-muted transition-colors hover:text-ide-text',
    denseDesktopToolbar ? 'rounded-lg p-1.5' : 'rounded-xl p-2'
  )
  const desktopLiveModeClass = 'border border-ide-accent/20 bg-ide-accent/8 text-ide-accent shadow-[0_10px_22px_rgba(59,130,246,0.12)]'

  return (
    <div
      data-markdown-studio-toolbar="true"
      className={clsx(
        'border-b border-ide-border/40 px-3',
        isCompactLayout
          ? 'py-1.5'
          : denseDesktopToolbar
            ? 'py-2'
            : 'py-3',
        !isCompactLayout && 'flex items-center justify-between gap-3 overflow-hidden'
      )}
    >
      {isCompactLayout ? (
        <div
          className="flex min-w-0 items-center gap-1.5"
          data-markdown-studio-compact-toolbar="true"
        >
          <div
            className="flex shrink-0 items-center gap-0.5"
            data-markdown-studio-mode-group="true"
          >
            <button
              type="button"
              onClick={() => activateEditMode('edit')}
              aria-pressed={effectiveMode === 'edit'}
              data-markdown-studio-mode-button="edit"
              className={clsx(
                compactModeActionClass,
                effectiveMode === 'edit' && (isEmbeddedSurface
                  ? 'markdown-studio-mode-button--active text-ide-accent'
                  : 'border-ide-accent/45 bg-ide-accent text-white hover:text-white')
              )}
            >
              <Edit3 size={13} />
              Write
            </button>
            <button
              type="button"
              onClick={() => activateEditMode('preview')}
              aria-pressed={effectiveMode === 'preview'}
              data-markdown-studio-mode-button="preview"
              className={clsx(
                compactModeActionClass,
                effectiveMode === 'preview' && (isEmbeddedSurface
                  ? 'markdown-studio-mode-button--active text-ide-accent'
                  : 'border-ide-accent/45 bg-ide-accent text-white hover:text-white')
              )}
            >
              <Eye size={13} />
              Read
            </button>
          </div>

          {effectiveMode === 'edit' ? (
            <div
              className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto"
              data-markdown-studio-compact-format-group="true"
            >
              <button
                type="button"
                onClick={() => insertMarkdown('**', '**')}
                className={compactFormatActionClass}
                title="Bold"
                aria-label="Bold"
              >
                <Bold size={14} />
              </button>
              <button
                type="button"
                onClick={() => insertMarkdown('*', '*')}
                className={compactFormatActionClass}
                title="Italic"
                aria-label="Italic"
              >
                <Italic size={14} />
              </button>
              <button
                type="button"
                onClick={() => insertMarkdown('`', '`')}
                className={compactFormatActionClass}
                title="Code"
                aria-label="Code"
              >
                <Code size={14} />
              </button>
              <button
                type="button"
                onClick={() => insertMarkdown('[[', ']]')}
                className={compactFormatActionClass}
                title="Document link"
                aria-label="Document link"
              >
                <Link2 size={14} />
              </button>
              <button
                type="button"
                onClick={() => insertMarkdown('#')}
                className={compactFormatActionClass}
                title="Tags"
                aria-label="Tags"
              >
                <Hash size={14} />
              </button>
              <button
                type="button"
                onClick={() => insertMarkdown('- ')}
                className={compactFormatActionClass}
                title="Bullet list"
                aria-label="Bullet list"
              >
                <List size={14} />
              </button>
              <button
                type="button"
                onClick={() => insertMarkdown('1. ')}
                className={compactFormatActionClass}
                title="Numbered list"
                aria-label="Numbered list"
              >
                <ListOrdered size={14} />
              </button>
              {allowCustomProfileManager && (
                <button
                  type="button"
                  onClick={() => setCustomProfileModalOpen(true)}
                  className={clsx(
                    compactStyleActionClass,
                    activeProfile && 'border-ide-accent/40 text-ide-accent'
                  )}
                  title="Manage custom markdown profiles"
                >
                  <Palette size={14} />
                  {activeProfile ? activeProfile.name : 'Style'}
                </button>
              )}
            </div>
          ) : null}
        </div>
      ) : (
        <>
          {!collapseDesktopFormatToolbar ? (
            <div className={clsx('flex min-w-0 flex-[1_1_18rem]', denseDesktopToolbar ? 'items-center' : 'flex-col gap-2')}>
              {!denseDesktopToolbar ? <div className="text-[11px] font-semibold uppercase tracking-[0.16em]">Format</div> : null}
              <div className={desktopToolbarGroupClass} data-markdown-studio-format-group="true">
                <button
                  type="button"
                  onClick={() => insertMarkdown('**', '**')}
                  className={desktopFormatButtonClass}
                  title="Bold"
                  aria-label="Bold"
                >
                  <Bold size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => insertMarkdown('*', '*')}
                  className={desktopFormatButtonClass}
                  title="Italic"
                  aria-label="Italic"
                >
                  <Italic size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => insertMarkdown('`', '`')}
                  className={desktopFormatButtonClass}
                  title="Code"
                  aria-label="Code"
                >
                  <Code size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => insertMarkdown('[[', ']]')}
                  className={desktopFormatButtonClass}
                  title="Document link"
                  aria-label="Document link"
                >
                  <Link2 size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => insertMarkdown('#')}
                  className={desktopFormatButtonClass}
                  title="Tags"
                  aria-label="Tags"
                >
                  <Hash size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => insertMarkdown('- ')}
                  className={desktopFormatButtonClass}
                  title="Bullet list"
                  aria-label="Bullet list"
                >
                  <List size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => insertMarkdown('1. ')}
                  className={desktopFormatButtonClass}
                  title="Numbered list"
                  aria-label="Numbered list"
                >
                  <ListOrdered size={14} />
                </button>
              </div>
            </div>
          ) : null}

          <div className={clsx('flex min-w-0 flex-[1_1_20rem] flex-nowrap', denseDesktopToolbar ? 'items-center justify-end gap-2' : 'items-end justify-end gap-3')}>
            {allowCustomProfileManager && (
              <div className="flex flex-col gap-2">
                <div className="text-[11px] font-semibold uppercase tracking-[0.16em]">Style</div>
                <button
                  type="button"
                  onClick={() => setCustomProfileModalOpen(true)}
                  className={clsx(
                    'inline-flex h-11 items-center gap-2 rounded-2xl border px-4 text-sm font-medium transition-colors',
                    activeProfile
                      ? 'border-ide-accent/35 text-ide-accent'
                      : 'border-ide-border/60 text-ide-muted hover:border-ide-accent/30 hover:text-ide-text'
                  )}
                  title="Manage custom markdown profiles"
                >
                  <Palette size={14} />
                  {activeProfile ? activeProfile.name : 'Style'}
                </button>
              </div>
            )}

            <div className={clsx('flex', denseDesktopToolbar ? 'items-center' : 'flex-col gap-2')}>
              {!denseDesktopToolbar ? <div className="text-[11px] font-semibold uppercase tracking-[0.16em]">Mode</div> : null}
              <div className={desktopToolbarGroupClass} data-markdown-studio-mode-group="true">
                <button
                  type="button"
                  onClick={() => activateEditMode('edit')}
                  aria-pressed={effectiveMode === 'edit'}
                  data-markdown-studio-mode-button="edit"
                  className={clsx(
                    desktopModeButtonClass,
                    effectiveMode === 'edit'
                      ? (isEmbeddedSurface ? 'markdown-studio-mode-button--active text-ide-accent' : 'bg-ide-accent text-white')
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                >
                  <Edit3 size={14} />
                  Edit
                </button>
                <button
                  type="button"
                  onClick={() => activateEditMode('live')}
                  aria-pressed={effectiveMode === 'live'}
                  data-markdown-studio-mode-button="live"
                  className={clsx(
                    desktopModeButtonClass,
                    effectiveMode === 'live'
                      ? (isEmbeddedSurface ? 'markdown-studio-mode-button--active text-ide-accent' : `${desktopLiveModeClass} hover:text-ide-accent`)
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                >
                  <FileText size={14} />
                  Live
                </button>
                <button
                  type="button"
                  onClick={() => activateEditMode('split')}
                  aria-pressed={effectiveMode === 'split'}
                  data-markdown-studio-mode-button="split"
                  className={clsx(
                    desktopModeButtonClass,
                    effectiveMode === 'split'
                      ? (isEmbeddedSurface ? 'markdown-studio-mode-button--active text-ide-accent' : 'bg-ide-accent text-white')
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                >
                  Split
                </button>
                <button
                  type="button"
                  onClick={() => activateEditMode('preview')}
                  aria-pressed={effectiveMode === 'preview'}
                  data-markdown-studio-mode-button="preview"
                  className={clsx(
                    desktopModeButtonClass,
                    effectiveMode === 'preview'
                      ? (isEmbeddedSurface ? 'markdown-studio-mode-button--active text-ide-accent' : 'bg-ide-accent text-white')
                      : 'text-ide-muted hover:text-ide-text'
                  )}
                >
                  <Eye size={14} />
                  Read
                </button>
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  )
}

export default MarkdownStudioToolbar
