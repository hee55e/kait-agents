/**
 * Hooks Index
 *
 * 모든 커스텀 훅을 한 곳에서 내보냅니다.
 * 쉬운 임포트를 위한 진입점.
 *
 * Usage:
 * ```ts
 * import { useTimeout, useThemeVariables, useBatchUpdate } from '../hooks'
 * ```
 */

// Timer & Lifecycle Hooks
export {
  useMounted,
  useSafeCallback,
  useTimeout,
  useInterval,
  useDebounce,
  useDebouncedCallback,
  useThrottledCallback,
  useAnimationFrame,
  useIdleCallback,
} from './useTimeout'

export type {
  TimerHookReturn,
  IntervalHookReturn,
  AnimationFrameHookReturn,
  IdleDeadline,
  IdleCallbackHookReturn,
} from './useTimeout'

// Theme & CSS Variable Hooks
export {
  useThemeVariables,
  getCSSVariable,
  getCSSVariables,
  invalidateCSSCache,
  FALLBACK_COLORS,
  getEdgeStyles,
  getNodePalette,
} from './useThemeVariables'

export type {
  EdgeStyle,
  EdgeStyles,
  NodePalette,
  UIColors,
  UseThemeVariablesReturn,
  CSSVariablesMap,
} from './useThemeVariables'

// Batch Update & Streaming Hooks
export {
  useBatchUpdate,
  useStreamBuffer,
  useEventAggregator,
  BatchProcessor,
} from './useBatchUpdate'

export type {
  BatchUpdateOptions,
  BatchUpdateReturn,
  StreamBufferOptions,
  StreamBufferReturn,
  AggregationRule,
  AggregationRules,
  AggregatedEvents,
  EventAggregatorReturn,
  BatchProcessorOptions,
} from './useBatchUpdate'

// Terminal Manager Hook
export { default as useTerminalManager, useTerminalCount } from './useTerminalManager'

export type {
  TerminalInfo,
  TerminalCount,
  UseTerminalManagerReturn,
} from './useTerminalManager'

// Voice Chat Hook
export { default as useVoiceChat } from './useVoiceChat'

export type {
  VoiceSettings,
  STTConfig,
  TTSConfig,
  VoiceAttachment,
  InterruptData,
  UseVoiceChatOptions,
  UseVoiceChatReturn,
} from './useVoiceChat'

// Link Preview Hook
export {
  default as useLinkPreview,
  prefetchLinkPreviews,
  getCachedPreview,
  getLinkPreviewCacheStats,
  clearLinkPreviewCache,
  extractUrls,
  StreamingUrlDetector,
  getStreamingUrlDetector,
} from './useLinkPreview'

export type {
  CacheStats,
  UseLinkPreviewOptions,
  UseLinkPreviewReturn,
} from './useLinkPreview'
export type { LinkPreviewData } from '../api/uiRuntime.contract'

// Segment Preferences Hook
export { default as useSegmentPreferences } from './useSegmentPreferences'

export type {
  SegmentPreferences,
  TemplateOption,
  SegmentTypeDefinition,
  SegmentTemplateSchema,
  UseSegmentPreferencesReturn,
} from './useSegmentPreferences'

// Sync & EventBus Hooks
export {
  default as useSyncFocus,
  useSyncSubscription,
  useGlobalSyncSubscription,
  useOptimisticSync,
  useSyncConnectionStatus,
  SyncTarget,
} from './useSyncFocus'

export type {
  SyncTargetType,
  SyncEvent,
  UseSyncFocusOptions,
  UseSyncFocusReturn,
  UseOptimisticSyncReturn,
} from './useSyncFocus'

// Gallery AI Binding Hook
export { default as useGalleryAI } from './useGalleryAI'

export type {
  AIInstance,
  InlineDataAttachment,
  GalleryItemAttachment,
  GalleryAttachment,
  ResponseBlock,
  AIResponseStatus,
  AIResponse,
  StreamEvent,
  StreamEventResult,
  UseGalleryAIReturn,
} from './useGalleryAI'

// Edge Types Hook (Manifest-based Edge Registry)
export { default as useEdgeTypes } from './useEdgeTypes'

// Responsive Hook
export { default as useMediaQuery, useMediaQuery as useResponsiveMediaQuery } from './useMediaQuery'
export type { UseMediaQueryOptions } from './useMediaQuery'
