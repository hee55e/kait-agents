import { memo, useMemo } from 'react'
import { buildMermaidPreviewHtml } from '../../../../utils/preview/builders'
import useStore from '../../../../stores/useStore'

interface MermaidRendererProps {
  chart: string
  className?: string
  theme?: 'light' | 'dark'
}

/**
 * Mermaid 다이어그램 렌더러
 * - 외부 의존성 Add 없이 iframe(srcDoc) 기반으로 격리 렌더링
 */
function MermaidRenderer({ chart, className = '', theme }: MermaidRendererProps) {
  const currentTheme = useStore((state) => state.theme)
  const effectiveTheme = theme || (currentTheme === 'light' ? 'light' : 'dark')

  const srcDoc = useMemo(
    () => buildMermaidPreviewHtml(chart || '', { theme: effectiveTheme, background: 'transparent' }),
    [chart, effectiveTheme]
  )

  if (!chart || !chart.trim()) return null

  return (
    <div className={`my-3 overflow-hidden rounded-xl border border-ide-border bg-ide-bg ${className}`}>
      <iframe
        title="Mermaid Diagram"
        srcDoc={srcDoc}
        sandbox="allow-scripts"
        className="h-[360px] w-full border-0"
      />
    </div>
  )
}

export default memo(MermaidRenderer)
