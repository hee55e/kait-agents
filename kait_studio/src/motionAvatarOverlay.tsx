import React from 'react'
import ReactDOM from 'react-dom/client'

import { MotionAvatarOverlayRoute } from './components/ai-instances/MotionAvatarOverlayRoute'
import './styles/motionAvatarOverlay.css'

const rootElement = document.getElementById('root')

if (!rootElement) {
  throw new Error('Motion avatar overlay root element not found')
}

document.documentElement.style.background = 'transparent'
document.body.style.background = 'transparent'
rootElement.style.background = 'transparent'

ReactDOM.createRoot(rootElement).render(
  <React.StrictMode>
    <MotionAvatarOverlayRoute />
  </React.StrictMode>,
)
