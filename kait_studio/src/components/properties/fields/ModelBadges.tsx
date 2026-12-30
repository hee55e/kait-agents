/** Model capability info */
interface Model {
  supports?: string[]
  context_window?: number
}

/** Component props */
interface ModelBadgesProps {
  model?: Model | null
}

/**
 * ModelBadges - 모델 Info 배지 컴포넌트
 */
function ModelBadges({ model }: ModelBadgesProps) {
  if (!model) return null

  return (
    <div className="flex flex-wrap gap-1 mb-2">
      {model.supports?.map((cap) => (
        <span
          key={cap}
          className="px-1.5 py-0.5 text-2xs text-ide-accent rounded"
        >
          {cap}
        </span>
      ))}
      {model.context_window && (
        <span className="px-1.5 py-0.5 text-2xs bg-ide-border text-ide-muted rounded">
          {(model.context_window / 1000).toFixed(0)}K ctx
        </span>
      )}
    </div>
  )
}

export default ModelBadges
