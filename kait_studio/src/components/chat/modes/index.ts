/**
 * Chat Modes
 *
 * Full → Panel → Mini 아키텍처
 *
 * Full: Source of Truth (모든 기능)
 * Panel: 사이드바용 (현재 ChatPanel)
 * Mini: 컴패니언/확장 프로그램용
 */

export { default as ChatMini } from './ChatMini'

// ChatPanel은 기존 위치 유지 (하위 호환성)
// import ChatPanel from '../ChatPanel'
