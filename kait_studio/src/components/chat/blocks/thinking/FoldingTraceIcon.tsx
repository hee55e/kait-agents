import clsx from 'clsx'

export type FoldingTraceState = 'active' | 'completed'

interface FoldingTraceIconProps {
  state: FoldingTraceState
  size?: number
  className?: string
  testId?: string
}

const TRACE_PATH = 'M2.2 5.5C4.2 3 7.4 3.1 8.3 5.2c.9 2.1-2 2.8-2.5 4.8-.4 1.7 1.5 2.7 4 1.9 1.8-.5 3-1.8 3.4-3.3'

export default function FoldingTraceIcon({
  state,
  size = 14,
  className,
  testId,
}: FoldingTraceIconProps) {
  const isActive = state === 'active'

  return (
    <svg
      viewBox="0 0 16 16"
      width={size}
      height={size}
      className={clsx('thinking-folding-trace', className)}
      data-thinking-icon-state={state}
      data-testid={testId}
      aria-hidden="true"
      focusable="false"
    >
      <path className="thinking-folding-trace__track" d={TRACE_PATH} pathLength="1" />
      {isActive && (
        <path className="thinking-folding-trace__live" d={TRACE_PATH} pathLength="1" />
      )}
      <circle className="thinking-folding-trace__origin" cx="2.2" cy="5.5" r="0.72" />
      <circle
        className="thinking-folding-trace__terminal"
        cx="13.2"
        cy="8.6"
        r={isActive ? 1.12 : 1.28}
        fill={isActive ? 'none' : 'currentColor'}
      />
    </svg>
  )
}
