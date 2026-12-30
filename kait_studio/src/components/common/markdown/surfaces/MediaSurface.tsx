import { useMemo } from 'react'

import { useTranslation } from '../../../../locales'
import { MAX_RICH_MEDIA_BYTES, parseRichMediaForDisplay } from '../richMedia'
import RichMediaRenderer from '../renderers/RichMediaRenderer'
import type { SurfaceComponentProps } from './surfaceContract'
import SurfaceSourceFallback from './SurfaceSourceFallback'

/**
 * `kait-media` surface: a declared media layout rendered as native cards.
 *
 * Invalid or incomplete payloads stay inspectable as text; this surface never infers a visual
 * role from a payload it could not validate.
 */
function MediaSurface({ code, ctx }: SurfaceComponentProps) {
  const block = useMemo(() => parseRichMediaForDisplay(code), [code])
  const { locale } = useTranslation()
  if (block) return <RichMediaRenderer block={block} />
  return (
    <SurfaceSourceFallback
      marker="data-rich-media-invalid"
      label={locale === 'ko' ? '이미지 구성 원문 보기' : 'Show media layout source'}
      code={code}
      maxChars={MAX_RICH_MEDIA_BYTES}
      pending={
        ctx.deferHighlighting
          ? {
              marker: 'data-rich-media-pending',
              label: locale === 'ko' ? '이미지 구성을 준비하고 있어요…' : 'Preparing image layout…',
            }
          : null
      }
    />
  )
}

export default MediaSurface
