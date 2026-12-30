import clsx from 'clsx'
import { Workflow } from 'lucide-react'

interface SkillGlyphProps {
  size?: number
  active?: boolean
  quiet?: boolean
  /** 부모(예: sk-tile)의 currentColor를 그대로 쓴다 — 자체 색 클래스 미적용 */
  inheritColor?: boolean
  className?: string
  /** 계정 스코프 표시용 아이콘. 없으면 기본 lucide 아이콘으로 폴백한다. */
  iconUrl?: string | null
  /** 아이콘 이미지를 부모 타일 전체에 채운다. 폴백 글리프 크기에는 영향 없음. */
  fill?: boolean
}

/**
 * Skill 아이콘 렌더의 단일 지점.
 *
 * `iconUrl`은 서버가 이미 검증·새니타이즈한 이미지 참조(http(s) URL,
 * `/api/v1/assets/images/...` 경로, base64 `data:image` URL)다. 항상 `<img>`
 * 컨텍스트로만 그린다 — SVG를 DOM에 인라인 삽입하면 스크립트가 실행된다.
 */
export default function SkillGlyph({
  size = 44,
  active = false,
  quiet = false,
  inheritColor = false,
  className,
  iconUrl,
  fill = false,
}: SkillGlyphProps) {
  if (iconUrl) {
    return (
      <img
        src={iconUrl}
        alt=""
        aria-hidden="true"
        loading="lazy"
        decoding="async"
        draggable={false}
        className={clsx('shrink-0 object-cover', fill ? 'h-full w-full' : 'rounded-[22%]', className)}
        {...(fill ? {} : { width: size, height: size, style: { width: size, height: size } })}
      />
    )
  }
  return (
    <Workflow
      size={size}
      strokeWidth={1.9}
      aria-hidden="true"
      className={clsx(
        'shrink-0 transition-colors duration-200',
        !inheritColor && (active ? 'text-ide-accent' : quiet ? 'text-ide-muted' : 'text-ide-muted'),
        className,
      )}
    />
  )
}
