import { useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'

import {
  resizeShellImageOutput,
  type ShellImageOutput,
} from './shellImageOutput'

interface ShellImageOutputPreviewProps {
  image: ShellImageOutput | null
  className?: string
  maxHeightPx?: number
}

export function ShellImageOutputPreview({
  image,
  className,
  maxHeightPx = 360,
}: ShellImageOutputPreviewProps) {
  const frameRef = useRef<HTMLDivElement | null>(null)
  const [viewportSize, setViewportSize] = useState({ width: 640, height: maxHeightPx })

  useEffect(() => {
    const node = frameRef.current
    if (!node) return

    const updateSize = () => {
      const rect = node.getBoundingClientRect()
      const width = Math.round(rect.width || node.clientWidth || 640)
      const height = Math.round(rect.height || node.clientHeight || maxHeightPx)
      setViewportSize({
        width: Math.max(1, width),
        height: Math.max(1, height),
      })
    }

    updateSize()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => updateSize())
    observer.observe(node)
    return () => observer.disconnect()
  }, [maxHeightPx])

  const resized = useMemo(() => {
    if (!image) return null
    return resizeShellImageOutput({
      intrinsicWidthPx: image.intrinsicWidthPx,
      intrinsicHeightPx: image.intrinsicHeightPx,
      viewportWidthPx: viewportSize.width,
      viewportHeightPx: viewportSize.height,
      maxHeightPx,
    })
  }, [image, maxHeightPx, viewportSize.height, viewportSize.width])

  if (!image || !resized) return null

  return (
    <div
      ref={frameRef}
      className={clsx(
        'rounded-xl border border-emerald-400/20 bg-[#07120f] p-2',
        className
      )}
      data-shell-image-output="true"
      data-resize-operation={image.resizeOperation}
    >
      <div className="mb-2 flex flex-wrap items-center gap-1.5 text-[10px] text-emerald-100/80">
        <span className="rounded bg-emerald-400/10 px-1.5 py-0.5 font-medium text-emerald-200">
          Terminal image output
        </span>
        {image.mediaType ? (
          <span className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-slate-300">
            {image.mediaType}
          </span>
        ) : null}
        {image.source ? (
          <span className="rounded bg-white/5 px-1.5 py-0.5 text-slate-400">
            {image.source}
          </span>
        ) : null}
        {image.protocols.map((protocol) => (
          <span key={protocol} className="rounded bg-cyan-400/10 px-1.5 py-0.5 text-cyan-200">
            {protocol}
          </span>
        ))}
        <span className="rounded bg-white/5 px-1.5 py-0.5 text-slate-400">
          resizeShellImageOutput {resized.widthPx}px{resized.heightPx ? `×${resized.heightPx}px` : ''}
        </span>
      </div>
      <img
        src={image.imageUrl}
        alt={image.alt}
        className="block rounded-lg border border-white/10 bg-black/20 object-contain"
        style={{
          width: `${resized.widthPx}px`,
          height: resized.heightPx ? `${resized.heightPx}px` : 'auto',
          maxWidth: '100%',
          maxHeight: `${maxHeightPx}px`,
        }}
      />
    </div>
  )
}
