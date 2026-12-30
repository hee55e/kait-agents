import { lazy } from 'react'

let chatMiniModulePromise: Promise<typeof import('../../components/chat/modes/ChatMini')> | null = null
let miniAIProfileSheetModulePromise: Promise<typeof import('../../components/chat/modes/MiniAIProfileSheet')> | null = null

function loadChatMiniModule() {
  chatMiniModulePromise ??= import('../../components/chat/modes/ChatMini')
  return chatMiniModulePromise
}

function loadMiniAIProfileSheetModule() {
  miniAIProfileSheetModulePromise ??= import('../../components/chat/modes/MiniAIProfileSheet')
  return miniAIProfileSheetModulePromise
}

export async function preloadMiniModeSurfaces(): Promise<void> {
  await Promise.all([
    loadChatMiniModule(),
    loadMiniAIProfileSheetModule(),
  ])
}

export const LazyMiniModeChatMini = lazy(loadChatMiniModule)
export const LazyMiniModeAIProfileSheet = lazy(loadMiniAIProfileSheetModule)
