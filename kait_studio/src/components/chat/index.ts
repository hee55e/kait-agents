/**
 * Chat Components
 *
 * Full → Panel → Mini 아키텍처
 *
 * 모드별 컴포넌트:
 * - ChatPanel: 사이드바 패널 모드 (기본)
 * - ChatMini: 컴패니언/확장 프로그램 모드
 *
 * 공유 로직:
 * - useChatCore: 모든 모드에서 공유하는 핵심 훅
 */

// 모드별 컴포넌트
export { default as ChatPanel } from './ChatPanel'
export { ChatMini } from './modes'

// 공유 컴포넌트
export { default as ChatMessage } from './ChatMessage'
export { default as ChatInput } from './ChatInput'
export { default as BlockRenderer } from './BlockRenderer'
export { default as SessionSelector } from './SessionSelector'

// 공유 훅
export { useChatCore } from './core'

// 기본 export (하위 호환성)
export { default } from './ChatPanel'
