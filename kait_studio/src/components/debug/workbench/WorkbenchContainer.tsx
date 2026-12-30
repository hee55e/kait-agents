import React, { useRef, useEffect, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { GripHorizontal, Minimize2, Maximize2, X, Bug } from 'lucide-react'

interface WorkbenchContainerProps {
  title: string
  isOpen: boolean
  onClose: () => void
  children: React.ReactNode
  initialPosition?: { x: number; y: number }
  width?: number
  height?: number
  isMinimized?: boolean
  onToggleMinimize?: () => void
}

interface UseDraggableContainerArgs {
  initialPosition?: { x: number; y: number }
  width: number
  isMinimized: boolean
  isOpen: boolean
}

interface UseDraggableContainerResult {
  containerRef: React.RefObject<HTMLDivElement | null>
  handleMouseDown: (event: React.MouseEvent) => void
}

function getDefaultPosition(width: number, isMinimized: boolean): { x: number; y: number } {
  return {
    x: window.innerWidth - (isMinimized ? 150 : width) - 20,
    y: window.innerHeight - 100,
  }
}

function useDraggableContainer({
  initialPosition,
  width,
  isMinimized,
  isOpen,
}: UseDraggableContainerArgs): UseDraggableContainerResult {
  const positionRef = useRef(initialPosition || getDefaultPosition(width, isMinimized))
  const isDraggingRef = useRef(false)
  const dragOffsetRef = useRef({ x: 0, y: 0 })
  const containerRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!containerRef.current) return
    const { x, y } = positionRef.current
    containerRef.current.style.transform = `translate3d(${x}px, ${y}px, 0)`
  }, [isOpen])

  useEffect(() => {
    const handleMouseMove = (event: MouseEvent) => {
      if (!isDraggingRef.current || !containerRef.current) return

      const newX = event.clientX - dragOffsetRef.current.x
      const newY = event.clientY - dragOffsetRef.current.y
      positionRef.current = { x: newX, y: newY }
      containerRef.current.style.transform = `translate3d(${newX}px, ${newY}px, 0)`
    }

    const handleMouseUp = () => {
      isDraggingRef.current = false
      containerRef.current?.removeAttribute('data-dragging')
      document.body.style.userSelect = ''
    }

    document.addEventListener('mousemove', handleMouseMove)
    document.addEventListener('mouseup', handleMouseUp)
    return () => {
      document.removeEventListener('mousemove', handleMouseMove)
      document.removeEventListener('mouseup', handleMouseUp)
    }
  }, [])

  const handleMouseDown = useCallback((event: React.MouseEvent) => {
    if (event.button !== 0 || !containerRef.current) return
    isDraggingRef.current = true
    containerRef.current.setAttribute('data-dragging', 'true')
    const { x, y } = positionRef.current
    dragOffsetRef.current = { x: event.clientX - x, y: event.clientY - y }
    document.body.style.userSelect = 'none'
  }, [])

  return { containerRef, handleMouseDown }
}

interface MinimizedHeaderProps {
  title: string
  onMouseDown: (event: React.MouseEvent) => void
  onClose: () => void
  onToggleMinimize?: () => void
}

function MinimizedHeader({
  title,
  onMouseDown,
  onClose,
  onToggleMinimize,
}: MinimizedHeaderProps) {
  return (
    <div
      className="flex items-center gap-2 p-2 bg-ide-elevated cursor-move select-none transition-colors"
      onMouseDown={onMouseDown}
      title="Drag to move"
    >
      <GripHorizontal size={14} className="text-ide-muted" />
      <Bug size={14} className="text-blue-400" />
      <span className="font-bold text-ide-text whitespace-nowrap">{title}</span>
      <div className="flex items-center gap-1 ml-2 pl-2 border-l border-white/10">
        {onToggleMinimize && (
          <button
            onClick={(event) => {
              event.stopPropagation()
              onToggleMinimize()
            }}
            className="text-ide-muted hover:text-ide-text p-1 rounded hover:bg-white/10"
            title="Expand"
          >
            <Maximize2 size={12} />
          </button>
        )}
        <button
          onClick={(event) => {
            event.stopPropagation()
            onClose()
          }}
          className="text-ide-muted hover:text-red-400 p-1 rounded hover:bg-white/10"
          title="Close"
        >
          <X size={12} />
        </button>
      </div>
    </div>
  )
}

interface ExpandedHeaderProps {
  title: string
  onMouseDown: (event: React.MouseEvent) => void
  onClose: () => void
  onToggleMinimize?: () => void
}

function ExpandedHeader({
  title,
  onMouseDown,
  onClose,
  onToggleMinimize,
}: ExpandedHeaderProps) {
  return (
    <div
      className="flex items-center justify-between p-2 bg-ide-elevated border-b border-ide-border cursor-move select-none shrink-0"
      onMouseDown={onMouseDown}
    >
      <div className="flex items-center gap-2 font-bold text-ide-text">
        <GripHorizontal size={14} className="text-ide-muted" />
        <Bug size={14} className="text-blue-400" />
        {title}
      </div>
      <div className="flex items-center gap-1">
        {onToggleMinimize && (
          <button
            onClick={onToggleMinimize}
            className="text-ide-muted hover:text-ide-text p-1 rounded hover:bg-white/10"
            title="Minimize"
          >
            <Minimize2 size={14} />
          </button>
        )}
        <button
          onClick={onClose}
          className="text-ide-muted hover:text-red-400 p-1 rounded hover:bg-white/10"
          title="Close"
        >
          <X size={14} />
        </button>
      </div>
    </div>
  )
}

export function WorkbenchContainer({
  title,
  isOpen,
  onClose,
  children,
  initialPosition,
  width = 600,
  height = 500,
  isMinimized = false,
  onToggleMinimize,
}: WorkbenchContainerProps) {
  const { containerRef, handleMouseDown } = useDraggableContainer({
    initialPosition,
    width,
    isMinimized,
    isOpen,
  })

  if (!isOpen) return null

  return createPortal(
    <div
      ref={containerRef}
      style={{
        width: isMinimized ? 'auto' : width,
        height: isMinimized ? 'auto' : height,
        position: 'fixed',
        top: 0,
        left: 0,
        zIndex: 50,
      }}
      className={`
        workbench-container bg-ide-bg border border-ide-border rounded-lg flex flex-col overflow-hidden text-xs font-mono shadow-none
        ${isMinimized ? 'w-auto h-auto' : ''}
      `}
    >
      {isMinimized ? (
        <MinimizedHeader
          title={title}
          onMouseDown={handleMouseDown}
          onClose={onClose}
          onToggleMinimize={onToggleMinimize}
        />
      ) : (
        <>
          <ExpandedHeader
            title={title}
            onMouseDown={handleMouseDown}
            onClose={onClose}
            onToggleMinimize={onToggleMinimize}
          />
          <div className="flex-1 overflow-hidden relative flex flex-col min-h-0">
            {children}
          </div>
        </>
      )}
    </div>,
    document.body
  )
}
