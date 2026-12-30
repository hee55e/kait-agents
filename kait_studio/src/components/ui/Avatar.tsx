import { forwardRef, memo, useState, type CSSProperties, type ImgHTMLAttributes, type ReactNode } from 'react'
import clsx from 'clsx'
import { User } from 'lucide-react'

// =============================================================================
// Types
// =============================================================================

export type AvatarSize = 'xs' | 'sm' | 'md' | 'lg' | 'xl'

export interface AvatarProps extends ImgHTMLAttributes<HTMLImageElement> {
  /** 이미지 URL */
  src?: string
  /** 대체 텍스트 */
  alt?: string
  /** 폴백 아이콘/텍스트 (Failed to load image/없을 때 표시) */
  fallback?: ReactNode
  /** 크기 */
  size?: AvatarSize
  /** 컨테이너 클래스 */
  containerClassName?: string
}

// =============================================================================
// Constants
// =============================================================================

const sizeClasses: Record<AvatarSize, string> = {
  xs: 'w-6 h-6',
  sm: 'w-8 h-8',
  md: 'w-10 h-10',
  lg: 'w-12 h-12',
  xl: 'w-16 h-16',
}

// =============================================================================
// Avatar Component
// =============================================================================

/**
 * Avatar Component
 *
 * 사용자/AI 프로필 이미지 표시
 * Failed to load image 시 자동으로 fallback 표시
 */
const Avatar = forwardRef<HTMLImageElement, AvatarProps>(function Avatar(
  {
    src,
    alt = 'Avatar',
    fallback = <User size={16} />,
    size = 'sm',
    className,
    containerClassName,
    style,
    decoding,
    ...props
  },
  ref
) {
  const [hasError, setHasError] = useState(false)
  const crispImageStyle: CSSProperties = {
    imageRendering: 'auto',
    objectPosition: 'center',
    ...style,
  }

  // src가 없거나 로드 에러가 발생하면 fallback 표시
  if (!src || hasError) {
    return (
      <div
        className={clsx(
          'rounded-full flex items-center justify-center bg-ide-elevated text-ide-muted overflow-hidden shrink-0',
          sizeClasses[size],
          containerClassName
        )}
      >
        {fallback}
      </div>
    )
  }

  return (
    <div
      className={clsx(
        'rounded-full overflow-hidden shrink-0 bg-ide-elevated',
        sizeClasses[size],
        containerClassName
      )}
    >
      <img
        ref={ref}
        src={src}
        alt={alt}
        className={clsx('w-full h-full object-cover', className)}
        decoding={decoding || 'async'}
        style={crispImageStyle}
        onError={() => setHasError(true)}
        {...props}
      />
    </div>
  )
})

export default memo(Avatar)
export { Avatar }
