import clsx from 'clsx'
import { type MouseEvent, type ReactNode, useCallback } from 'react'

import useStore from '../../../../stores/useStore'
import { useResolveChatViewportScopeForOpen } from '../../../chat/ChatRuntimeScopeContext'
import { applyViewportScopeState } from '../../../chat/core/viewportScope'
import { resolveCorpusPathViewportOpenTarget } from '../../../viewport/corpusPathViewportOpenTarget'
import { resolveFilePathViewportOpenTarget } from '../../../viewport/filePathViewportOpenTarget'
import type { MarkdownFileReference } from '../fileReferences'
import { FILE_REFERENCE_ICON_CLASSNAME, resolveFileReferenceIconSource } from '../fileReferenceIcons'

interface FileReferenceLinkProps {
  reference: MarkdownFileReference
  label?: ReactNode
  className?: string
}

function toDisplaySlashPath(value: string): string {
  return value.replace(/\\/g, '/')
}

function compactPath(value: string): string {
  const slashPath = toDisplaySlashPath(value)
  const segments = slashPath.split('/').filter(Boolean)
  if (segments.length <= 3) return slashPath

  const first = slashPath.startsWith('/') ? '/' : segments[0]
  const tail = segments.slice(-2).join('/')
  return `${first}/…/${tail}`
}

function isPlainLeftClick(event: MouseEvent<HTMLAnchorElement>): boolean {
  if (event.defaultPrevented) return false
  if (typeof event.button === 'number' && event.button !== 0) return false
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false
  return true
}

function shouldOpenHtmlReferenceInBrowser(reference: MarkdownFileReference): boolean {
  return reference.kind === 'html' && reference.href.startsWith('file:')
}

function buildHoverLabel(reference: MarkdownFileReference): string {
  const path = toDisplaySlashPath(reference.path)
  const pathWithLine = reference.lineNumber ? `${path} (line ${reference.lineNumber})` : path
  return reference.action === 'reveal'
    ? `Show in File Explorer: ${pathWithLine}`
    : pathWithLine
}

function resolveFileReferenceViewportTarget(reference: MarkdownFileReference, storeState?: unknown): {
  slotType: string
  initialState: Record<string, unknown>
  title: string
} {
  const corpusTarget = resolveCorpusPathViewportOpenTarget({
    path: reference.path,
    storeState,
  })
  if (corpusTarget) return corpusTarget

  if (shouldOpenHtmlReferenceInBrowser(reference)) {
    return {
      slotType: 'browser',
      initialState: {
        initial_url: reference.href,
        url: reference.href,
        last_opened_url: reference.href,
        navigation_source: 'markdown_file_reference',
        viewport_title_mode: 'auto',
        browser_title_mode: 'auto',
      },
      title: `HTML · ${reference.fileName}`,
    }
  }

  return resolveFilePathViewportOpenTarget({
    path: reference.path,
    fileName: reference.fileName,
  })
}

export function FileReferenceLink({ reference, label, className }: FileReferenceLinkProps) {
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()
  const iconSource = resolveFileReferenceIconSource(reference)
  const visibleLabel = label || compactPath(reference.displayPath)
  const trailingLabel = reference.lineNumber ? ` line ${reference.lineNumber}` : ''
  const hoverLabel = buildHoverLabel(reference)

  const handleClick = useCallback((event: MouseEvent<HTMLAnchorElement>) => {
    if (!isPlainLeftClick(event)) return

    const store = useStore.getState() as {
      createViewportInstance?: (type: string, initialState?: Record<string, unknown>, title?: string | null) => string | null
      activateViewport?: (instanceId: string) => void
      viewportPanelOpen?: boolean
      toggleViewportPanel?: () => void
      setActiveSidebarView?: (view: string) => void
    }

    event.preventDefault()
    const openInKait = () => {
      if (reference.action === 'reveal' && !reference.extension) {
        store.setActiveSidebarView?.('files')
        window.setTimeout(() => {
          window.dispatchEvent(new CustomEvent('kait:file-explorer:navigate', { detail: { path: reference.path } }))
        }, 40)
        return
      }
      if (typeof store.createViewportInstance !== 'function') return

      const viewportScope = resolveViewportScopeForOpen()
      const target = resolveFileReferenceViewportTarget(reference, store)
      const initialState = target.slotType === 'file'
        ? {
            ...target.initialState,
            diff: null,
            diff_view_mode: null,
            markdown_file_reference: true,
            ...(reference.lineNumber ? { line_number: reference.lineNumber } : {}),
          }
        : {
            ...target.initialState,
            markdown_file_reference: true,
            ...(reference.lineNumber ? { line_number: reference.lineNumber } : {}),
          }

      const createdId = store.createViewportInstance(
        target.slotType,
        applyViewportScopeState(initialState, viewportScope),
        target.title
      )
      if (createdId && typeof store.activateViewport === 'function') {
        store.activateViewport(createdId)
      }
      if (!viewportScope && store.viewportPanelOpen === false && typeof store.toggleViewportPanel === 'function') {
        store.toggleViewportPanel()
      }
    }

    if (reference.action === 'reveal') {
      const revealPath = window.kaitDesktop?.shellPath?.revealPath
      if (typeof revealPath === 'function') {
        void revealPath(reference.path)
          .then((result) => {
            if (!result?.success) openInKait()
          })
          .catch(openInKait)
        return
      }
    }

    openInKait()
  }, [reference, resolveViewportScopeForOpen])

  return (
    <a
      href={reference.href}
      onClick={handleClick}
      title={hoverLabel}
      aria-label={reference.action === 'reveal' ? hoverLabel : `Open ${hoverLabel}`}
      className={clsx(
        'group/file-ref not-prose mx-[0.08rem] inline-flex max-w-full items-baseline gap-1 rounded-[0.18rem] px-0 py-0 align-baseline text-[0.93em] font-semibold leading-[1.35] no-underline outline-none transition-colors duration-150',
        'text-ide-accent hover:text-[var(--accent-hover)] focus-visible:text-[var(--accent-hover)]',
        'focus-visible:ring-2 focus-visible:ring-ide-accent/30 focus-visible:ring-offset-2 focus-visible:ring-offset-ide-bg',
        className
      )}
      data-file-reference="true"

      data-file-reference-action={reference.action}
      data-file-reference-icon={iconSource.iconId}
      data-tooltip={hoverLabel}
      data-tooltip-position="top"
    >
      <span
        aria-hidden="true"
        className={`${FILE_REFERENCE_ICON_CLASSNAME} relative top-[0.16em] inline-block h-[1.08em] w-[1.08em] shrink-0 select-none [&>svg]:block [&>svg]:h-full [&>svg]:w-full`}
        dangerouslySetInnerHTML={{ __html: iconSource.svg }}
      />
      <span className="min-w-0 truncate font-mono tracking-[-0.025em] decoration-dotted underline-offset-[0.22em] group-hover/file-ref:underline group-focus-visible/file-ref:underline">
        {visibleLabel}
      </span>
      {trailingLabel && (
        <span className="shrink-0 font-mono text-[0.86em] font-bold text-ide-muted group-hover/file-ref:text-[color-mix(in_oklch,var(--accent-primary)_72%,var(--text-muted))] group-focus-visible/file-ref:text-[color-mix(in_oklch,var(--accent-primary)_72%,var(--text-muted))]">
          {trailingLabel}
        </span>
      )}
    </a>
  )
}
