import type { ReactNode } from 'react'

export interface DefinitionListEntry {
  term: ReactNode[]
  definitions: ReactNode[][]
}

interface DefinitionListRendererProps {
  entries: DefinitionListEntry[]
  className?: string
}

function DefinitionListRenderer({ entries, className = '' }: DefinitionListRendererProps) {
  if (!entries.length) return null

  return (
    <dl className={`my-3 rounded-lg border border-ide-border/70 bg-ide-panel/20 p-3 ${className}`}>
      {entries.map((entry, index) => (
        <div key={`dl-entry-${index}`} className="mb-3 last:mb-0">
          <dt className="font-semibold text-ide-text">{entry.term}</dt>
          {entry.definitions.map((definition, definitionIndex) => (
            <dd key={`dl-def-${index}-${definitionIndex}`} className="ml-4 mt-1 leading-relaxed text-ide-muted">
              {definition}
            </dd>
          ))}
        </div>
      ))}
    </dl>
  )
}

export default DefinitionListRenderer
