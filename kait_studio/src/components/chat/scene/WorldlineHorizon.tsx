import type { ChatSceneDensity } from './chatSceneContract'

export interface WorldlineHorizonProps {
  density: ChatSceneDensity
  className?: string
}

/**
 * Pointer-inert, paint-contained atmosphere for explicitly immersive chat shells.
 * Content, focus, and runtime status remain owned by the shell and chat renderer.
 */
export default function WorldlineHorizon({
  density,
  className,
}: WorldlineHorizonProps) {
  const classes = [
    'chat-worldline-scene',
    `chat-worldline-scene--${density}`,
    className,
  ].filter(Boolean).join(' ')

  return (
    <div className={classes} aria-hidden="true">
      <span className="chat-worldline-scene__light" />
      <span className="chat-worldline-scene__band chat-worldline-scene__band--near" />
      <span className="chat-worldline-scene__band chat-worldline-scene__band--far" />
      <span className="chat-worldline-scene__vignette" />
    </div>
  )
}
