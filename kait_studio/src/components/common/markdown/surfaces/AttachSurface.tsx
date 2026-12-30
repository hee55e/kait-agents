import { useCallback, useMemo, useState } from 'react'

import { useTranslation } from '../../../../locales'
import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import { downloadUrlAsFile } from '../../../../services/downloadFile'
import { attachFacts, parseAttachBlock, type AttachItem, type AttachKind } from '../attachSurface'
import { resolveFileIconSource } from '../fileReferenceIcons'
import type { MarkdownFileReferenceKind } from '../fileReferences'
import {
  resolveEmbeddedMediaPreview,
  useEmbeddedMediaPreviewOpener,
} from '../renderers/MediaEmbedRenderer'
import type { SurfaceComponentProps } from './surfaceContract'
import SurfaceSourceFallback from './SurfaceSourceFallback'

/**
 * `kait-attach` surface: files the model hands to the Owner.
 *
 * A different object from `kait-media`, and the difference is the whole card. A media card is
 * content to look at, identified by its pixels and its layout. An attachment is a file to open,
 * save or send on, identified by its name, type, size and page count. So this card shows a file
 * row — icon, name, one facts line — not a picture frame.
 *
 * Studio's binding is deliberately the plainest of the front ends. The reference draws a rounded
 * file row with the facts line under the name; nothing here invents a second visual language for
 * it. The icon comes from the same resolver the inline file references use, so a PDF handed over
 * as an attachment and a PDF mentioned in prose carry the same mark.
 *
 * Both actions reuse owners that already exist rather than re-implementing them:
 *  - open goes through the embedded-media preview opener, which is the same path a media card uses
 *    to put something in a viewport;
 *  - download goes through the shared save helper, because the fetch/blob/anchor sequence has
 *    timing that should be wrong in one place at most.
 *
 * An unreadable payload stays inspectable as source. An attachment card that drew nothing would
 * hide the file the model meant to hand over, and the human could not tell a broken payload from
 * an empty one.
 */

/** Which file-reference icon family an attachment kind belongs to. */
const ATTACH_KIND_ICON_KIND: Readonly<Record<AttachKind, MarkdownFileReferenceKind>> = {
  pdf: 'pdf',
  video: 'video',
  audio: 'audio',
  image: 'image',
  doc: 'document',
  sheet: 'document',
  slide: 'document',
  archive: 'file',
  text: 'text',
  other: 'file',
}

function AttachRow({ item }: { item: AttachItem }) {
  const { locale } = useTranslation()
  const ko = locale === 'ko'
  const openPreview = useEmbeddedMediaPreviewOpener()
  const [busy, setBusy] = useState(false)
  // A save that neither works nor says so is indistinguishable from a dead button, which is
  // exactly how this card failed on a phone: the tap did nothing and reported nothing.
  const [failed, setFailed] = useState(false)

  const url = useMemo(() => resolveMediaUrlForRender(item.asset) || item.asset, [item.asset])
  const icon = useMemo(
    () => resolveFileIconSource({ fileName: item.name, kind: ATTACH_KIND_ICON_KIND[item.kind] }),
    [item.kind, item.name],
  )
  const facts = useMemo(() => attachFacts(item, { ko }), [item, ko])

  // Resolved up front, not on press, because its absence decides whether the button exists. An
  // attachment whose kind has no viewport — an archive, a plain text file — must not offer a button
  // that quietly turns into a download: the label would be describing something else.
  const preview = useMemo(
    () => resolveEmbeddedMediaPreview(url, { fileName: item.name }),
    [item.name, url],
  )

  const handleOpen = useCallback(() => {
    if (!preview) return
    openPreview(preview)
  }, [openPreview, preview])

  const handleDownload = useCallback(() => {
    setBusy(true)
    setFailed(false)
    void downloadUrlAsFile(url, item.name)
      .catch(() => setFailed(true))
      .finally(() => setBusy(false))
  }, [item.name, url])

  return (
    <li className="flex min-w-0 items-center gap-3 px-3 py-2.5" data-kait-attach-item={item.kind}>
      <span
        aria-hidden="true"
        className="relative inline-block h-8 w-8 shrink-0 select-none [&>svg]:block [&>svg]:h-full [&>svg]:w-full"
        dangerouslySetInnerHTML={{ __html: icon.svg }}
      />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="min-w-0 truncate font-mono text-[0.86rem] font-medium tracking-[-0.02em] text-ide-text">
            {item.title || item.name}
          </span>
          {item.badge ? (
            <span className="shrink-0 rounded-full bg-ide-border/45 px-1.5 py-[0.05rem] text-[10px] font-medium text-ide-muted">
              {item.badge}
            </span>
          ) : null}
        </span>
        {/* The facts line is the file's identity on screen: `10페이지 · 16.9MB · pdf`. Shared
            formatting, because two front ends drawing it differently would make one file look
            like two. */}
        <span className="truncate text-[0.72rem] text-ide-muted" data-kait-attach-facts="true">
          {facts.join(' · ')}
        </span>
        {item.description ? (
          <span className="mt-0.5 line-clamp-2 text-[0.72rem] text-ide-muted">{item.description}</span>
        ) : null}
        {failed ? (
          <span className="mt-0.5 text-[0.72rem] text-ide-error" role="alert" data-kait-attach-error="true">
            {ko ? '저장하지 못했습니다. 다시 눌러 주세요.' : 'Could not save the file. Try again.'}
          </span>
        ) : null}
        {item.meta && item.meta.length > 0 ? (
          <span className="mt-0.5 flex min-w-0 flex-wrap gap-x-2 gap-y-0.5 text-[0.7rem] text-ide-muted">
            {item.meta.map((entry) => (
              <span key={entry} className="truncate">{entry}</span>
            ))}
          </span>
        ) : null}
      </span>
      <span className="flex shrink-0 items-center gap-1">
        {preview ? (
          <button
            type="button"
            onClick={handleOpen}
            className="rounded-lg border border-ide-border/60 px-2 py-1 text-[0.7rem] font-medium text-ide-text transition-colors hover:border-ide-border hover:bg-ide-border/25"
            aria-label={ko ? `${item.name} 열기` : `Open ${item.name}`}
          >
            {ko ? '열기' : 'Open'}
          </button>
        ) : null}
        <button
          type="button"
          onClick={handleDownload}
          disabled={busy}
          className="rounded-lg border border-ide-border/60 px-2 py-1 text-[0.7rem] font-medium text-ide-muted transition-colors hover:border-ide-border hover:text-ide-text disabled:opacity-50"
          aria-label={ko ? `${item.name} 다운로드` : `Download ${item.name}`}
        >
          {ko ? '다운로드' : 'Download'}
        </button>
      </span>
    </li>
  )
}

function AttachSurface({ code }: SurfaceComponentProps) {
  const block = useMemo(() => parseAttachBlock(code), [code])
  const { locale } = useTranslation()
  const ko = locale === 'ko'

  if (!block) {
    return (
      <SurfaceSourceFallback
        marker="data-kait-attach-invalid"
        label={ko ? '첨부 카드 원문 보기' : 'Show attachment card source'}
        code={code}
      />
    )
  }

  return (
    <section
      className="my-2 w-full min-w-0 max-w-[32rem] overflow-hidden rounded-xl border border-ide-border/60 bg-ide-panel/60"
      data-kait-attach="true"
      aria-label={block.title || (ko ? '첨부 파일' : 'Attachments')}
    >
      {block.title ? (
        <h3 className="border-b border-ide-border/40 px-3 py-2 text-[0.78rem] font-medium text-ide-text">
          {block.title}
        </h3>
      ) : null}
      <ul className="flex min-w-0 flex-col divide-y divide-ide-border/35">
        {block.items.map((item) => (
          <AttachRow key={`${item.asset}:${item.name}`} item={item} />
        ))}
      </ul>
    </section>
  )
}

export default AttachSurface
