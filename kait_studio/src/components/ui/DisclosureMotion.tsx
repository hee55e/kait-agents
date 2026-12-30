import { useEffect, useState, type ReactNode, type TransitionEvent } from 'react'
import clsx from 'clsx'

export interface DisclosureMotionProps {
  open: boolean
  children: ReactNode
  className?: string
  bodyClassName?: string
  id?: string
  role?: string
  ariaLabel?: string
  unmountOnExit?: boolean
}

/**
 * Global owner for bounded disclosure reveal and collapse motion.
 *
 * Use this for accordion, details, inspector, tool result, and inline process
 * bodies that are conditionally revealed. The CSS contract lives in
 * util_animations.css under [data-disclosure-motion].
 */
export function DisclosureMotion({
  open,
  children,
  className,
  bodyClassName,
  id,
  role,
  ariaLabel,
  unmountOnExit = true,
}: DisclosureMotionProps) {
  const [present, setPresent] = useState(open || !unmountOnExit)
  const [motionState, setMotionState] = useState<'open' | 'closed'>(open ? 'open' : 'closed')
  const shouldRender = open || present || !unmountOnExit
  const renderedState = open ? 'open' : motionState

  useEffect(() => {
    if (open) {
      // Opening must be same-render visible. Motion must never be a gate before content appears.
      setPresent(true)
      setMotionState('open')
      return undefined
    }

    setMotionState('closed')
    if (!unmountOnExit) {
      setPresent(true)
    }

    return undefined
  }, [open, unmountOnExit])

  if (!shouldRender) {
    return null
  }

  const handleTransitionEnd = (event: TransitionEvent<HTMLDivElement>) => {
    if (event.currentTarget !== event.target) return
    if (!open && unmountOnExit) {
      setPresent(false)
    }
  }

  return (
    <div
      id={id}
      role={role}
      aria-label={ariaLabel}
      aria-hidden={open ? undefined : true}
      data-disclosure-motion="true"
      data-state={renderedState}
      className={clsx('disclosure-motion', className)}
      onTransitionEnd={handleTransitionEnd}
    >
      <div data-disclosure-motion-body="true" className={clsx('disclosure-motion__body', bodyClassName)}>
        {children}
      </div>
    </div>
  )
}
