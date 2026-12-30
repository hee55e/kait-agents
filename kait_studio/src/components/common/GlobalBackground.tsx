import React, { memo } from 'react'
import useStore from '../../stores/useStore'
import { shallow } from 'zustand/shallow'

const GlobalBackground = memo(function GlobalBackground() {
  const {
    backgroundType,
    backgroundUrl,
    backgroundOpacity,
    backgroundBrightness,
    backgroundBlur,
  } = useStore((state) => ({
    backgroundType: state.backgroundType,
    backgroundUrl: state.backgroundUrl,
    backgroundOpacity: state.backgroundOpacity,
    backgroundBrightness: state.backgroundBrightness,
    backgroundBlur: state.backgroundBlur,
  }), shallow)

  if (backgroundType === 'none' || !backgroundUrl) {
    return null
  }

  return (
    <div 
      data-kait-global-background
      aria-hidden="true"
      className="absolute inset-0 pointer-events-none overflow-hidden"
      style={{
        opacity: backgroundOpacity,
        filter: `brightness(${backgroundBrightness}) blur(${backgroundBlur}px)`,
      }}
    >
      {backgroundType === 'image' ? (
        <img
          src={backgroundUrl}
          alt=""
          className="w-full h-full object-cover"
        />
      ) : (
        <video
          src={backgroundUrl}
          autoPlay
          muted
          loop
          playsInline
          className="w-full h-full object-cover"
        />
      )}
      {/* Readability Overlay - Optional but recommended if text becomes hard to read */}
      <div className="absolute inset-0 bg-black/10" />
    </div>
  )
})

export default GlobalBackground
