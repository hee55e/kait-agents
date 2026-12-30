import { Folder } from 'lucide-react'

/** Two category roles; deeper nesting stays legible through indentation, not new glyphs. */
export default function AICategoryIcon({ depth }: { depth: number }) {
  const isRoot = depth === 0

  return (
    <Folder
      size={12}
      aria-hidden="true"
      className={`shrink-0 ${isRoot ? 'text-ide-text/70' : 'text-ide-muted'} group-hover/ai-category:text-ide-text`}
      fill={isRoot ? 'currentColor' : 'none'}
      fillOpacity={isRoot ? 0.28 : undefined}
      strokeWidth={isRoot ? 1.5 : 1.75}
      data-category-role={isRoot ? 'root' : 'nested'}
    />
  )
}
