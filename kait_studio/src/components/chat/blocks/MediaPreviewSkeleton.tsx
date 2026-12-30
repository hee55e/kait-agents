/**
 * MediaPreviewSkeleton - 미디어 Create 중 프리뷰 스켈레톤
 *
 * output_type에 따라 다른 스켈레톤 UI를 렌더링:
 * - image: shimmer 애니메이션 + 해상도 표시
 * - video: 프로그레스 바 + 메타 Info
 * - audio: 웨이브폼 애니메이션
 * - default: 기본 로더
 */

import { memo, useMemo } from 'react'
import { Image as ImageIcon, Film, AudioLines, Loader2 } from 'lucide-react'

/** Preview metadata */
export interface PreviewMeta {
  width?: number
  height?: number
  duration?: number
  format?: string
}

/** Component props */
export interface MediaPreviewSkeletonProps {
  outputType?: 'image' | 'video' | 'audio' | string
  preview?: PreviewMeta | string | unknown
  progress?: number
  status?: 'running' | 'downloading' | string
  statusMessage?: string
  estimatedTime?: number
  startTime?: number
}

function MediaPreviewSkeleton({
  outputType,
  preview,
  progress = 0,
  status,
  statusMessage,
  estimatedTime,
  startTime,
}: MediaPreviewSkeletonProps) {
  const previewMeta = (typeof preview === 'object' && preview !== null ? preview : {}) as PreviewMeta
  const { width = 512, height = 512, duration } = previewMeta
  const aspectRatio = width / height

  // 경과 시간 계산 (초)
  const elapsed = startTime ? Math.floor((Date.now() - startTime) / 1000) : 0

  // 예상 진행률 계산 (progress가 없을 때 시간 기반)
  const estimatedProgress = useMemo(() => {
    if (progress > 0) return progress
    if (estimatedTime && elapsed > 0) {
      return Math.min(95, Math.floor((elapsed / estimatedTime) * 100))
    }
    return 0
  }, [progress, estimatedTime, elapsed])

  switch (outputType) {
    case 'image':
      return (
        <div
          className="media-preview-skeleton image-skeleton"
          style={{
            aspectRatio,
            maxWidth: Math.min(width, 512),
          }}
        >
          {/* Shimmer 애니메이션 */}
          <div className="skeleton-shimmer" />

          {/* 해상도 표시 */}
          <div className="skeleton-meta">
            {width} × {height}
          </div>

          {/* 중앙 아이콘 */}
          <div className="skeleton-center">
            <ImageIcon className="skeleton-icon animate-pulse" size={48} />
            <span className="skeleton-status">Generating image...</span>
          </div>
        </div>
      )

    case 'video':
      return (
        <div
          className="media-preview-skeleton video-skeleton"
          style={{
            aspectRatio: width && height ? width / height : 16 / 9,
            maxWidth: 640,
            minHeight: 200,
          }}
        >
          {/* 배경 그라데이션 */}
          <div className="skeleton-gradient" />

          {/* 프로그레스 바 */}
          <div className="skeleton-progress-track">
            <div
              className="skeleton-progress-bar"
              style={{ width: `${estimatedProgress}%` }}
            />
          </div>

          {/* 메타 Info */}
          <div className="skeleton-meta">
            {width && height ? `${width} × ${height}` : '1280 × 720'}
            {duration && ` / ${duration}s`}
          </div>

          {/* 중앙 상태 */}
          <div className="skeleton-center">
            <Film className="skeleton-icon" size={48} />
            <span className="skeleton-status">
              {status === 'downloading' ? 'Downloading...' : 'Generating video...'}
            </span>
            {estimatedProgress > 0 && (
              <span className="skeleton-progress-text">{estimatedProgress}%</span>
            )}
            {estimatedTime && elapsed > 0 && estimatedProgress < 100 && (
              <span className="skeleton-time">
                yak{Math.max(0, Math.ceil((estimatedTime - elapsed) / 60))} min left
              </span>
            )}
          </div>
        </div>
      )

    case 'audio':
      return (
        <div className="media-preview-skeleton audio-skeleton">
          {/* 웨이브폼 애니메이션 */}
          <div className="skeleton-waveform">
            {Array.from({ length: 20 }).map((_, i) => (
              <div
                key={i}
                className="waveform-bar"
                style={{
                  animationDelay: `${i * 0.05}s`,
                }}
              />
            ))}
          </div>

          {/* 상태 텍스트 */}
          <div className="skeleton-audio-status">
            <AudioLines size={16} className="animate-pulse" />
            <span>Generating audio...</span>
          </div>
        </div>
      )

    default:
      return (
        <div className="media-preview-skeleton default-skeleton">
          <Loader2 size={20} className="animate-spin" />
          <span>{statusMessage || 'Processing...'}</span>
        </div>
      )
  }
}

export default memo(MediaPreviewSkeleton)
