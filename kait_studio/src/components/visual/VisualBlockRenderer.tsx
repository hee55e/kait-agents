import { memo, type ComponentType } from 'react'
import { AlertTriangle, Image as ImageIcon } from 'lucide-react'

// Component Registry (동적 import로 확장 가능)
import ImageCarousel from './ImageCarousel'
import DataTable from './DataTable'
import Chart from './Chart'
import CodeArtifact from './CodeArtifact'
import ArtifactCard from './ArtifactCard'

/**
 * VisualBlock Types
 */
interface VisualBlockData {
  [key: string]: unknown
}

interface VisualComponentProps {
  data: VisualBlockData | null
  interactive?: boolean
  version?: string
  title?: string
}

interface VisualBlock {
  component: string
  component_version?: string
  data?: VisualBlockData | string
  data_ref?: {
    ref_type: string
    value: string
    [key: string]: unknown
  }
  title?: string
  interactive?: boolean
}

interface VisualBlockRendererProps {
  block: VisualBlock
}

interface UnknownComponentProps {
  component: string
  data?: VisualBlockData | string | null
}

interface LoadingComponentProps {
  component: string
}

/**
 * Visual Block Component Registry
 * UVIP 설계: component name → React Component 매핑
 *
 * 새 컴포넌트 Add 시:
 * 1. components/visual/에 컴포넌트 파일 Create
 * 2. 여기에 import Add
 * 3. COMPONENT_REGISTRY에 등록
 */
const COMPONENT_REGISTRY: Record<string, ComponentType<VisualComponentProps>> = {
  image_carousel: ImageCarousel as ComponentType<VisualComponentProps>,
  data_table: DataTable as ComponentType<VisualComponentProps>,
  chart: Chart as ComponentType<VisualComponentProps>,
  code_artifact: CodeArtifact as ComponentType<VisualComponentProps>,
  artifact: ArtifactCard as ComponentType<VisualComponentProps>,  // AI Create 아티팩트 (HTML, React, SVG, Mermaid, Code)
}

/**
 * Fallback Component - 알 수 없는 컴포넌트 타입용
 */
function UnknownComponent({ component }: UnknownComponentProps) {
  return (
    <div className="flex items-center gap-2 p-3 rounded-lg border">
      <AlertTriangle size={16} className="text-ide-warning flex-shrink-0" />
      <div className="text-sm">
        <span className="text-ide-warning font-medium">Unknown Visual Component: </span>
        <code className="text-ide-muted">{component}</code>
      </div>
    </div>
  )
}

/**
 * Loading Component - 데이터 로딩 중
 */
function LoadingComponent({ component }: LoadingComponentProps) {
  return (
    <div className="flex items-center gap-3 p-4 rounded-lg bg-ide-panel border border-ide-border animate-pulse">
      <ImageIcon size={20} className="text-ide-muted" />
      <div className="flex-1">
        <div className="h-3 bg-ide-border rounded w-1/3 mb-2" />
        <div className="h-2 bg-ide-border rounded w-1/2" />
      </div>
    </div>
  )
}

/**
 * VisualBlockRenderer
 *
 * UVIP 세그먼트를 받아서 적절한 컴포넌트로 라우팅
 *
 * @param block - visual_block 세그먼트
 * @param block.component - 컴포넌트 이름 (예: "image_carousel")
 * @param block.component_version - 컴포넌트 버전
 * @param block.data - 인라인 데이터 (data 또는 data_ref 중 하나)
 * @param block.data_ref - 외부 데이터 참조
 * @param block.title - 블록 제목 (Select)
 * @param block.interactive - 사용자 조작 가능 여부
 */
function VisualBlockRenderer({ block }: VisualBlockRendererProps) {
  const {
    component,
    component_version,
    data,
    data_ref,
    title,
    interactive = true
  } = block

  // 1. 컴포넌트 레지스트리에서 찾기
  const Component = COMPONENT_REGISTRY[component]

  if (!Component) {
    return <UnknownComponent component={component} data={data} />
  }

  // 2. 데이터 처리
  // data_ref인 경우 향후 resolver 로직 Add 필요
  // 지금은 data만 지원
  // ⚠️ Gemini Structured Output은 data를 JSON 문자열로 반환할 수 있음
  let resolvedData: VisualBlockData | null = typeof data === 'object' ? data : null
  if (typeof data === 'string') {
    try {
      resolvedData = JSON.parse(data) as VisualBlockData
    } catch (e) {
      console.warn('[VisualBlockRenderer] Failed to parse data string:', e)
    }
  }

  if (!resolvedData && data_ref) {
    // TODO: data_ref resolver 구현 (tool_result 조회 등)
    return <LoadingComponent component={component} />
  }

  // 3. 컴포넌트 렌더링
  return (
    <div className="visual-block my-2">
      {title && (
        <div className="text-sm font-medium text-ide-text mb-2">{title}</div>
      )}
      <Component
        data={resolvedData}
        interactive={interactive}
        version={component_version}
      />
    </div>
  )
}

// Export registry for external access (디버깅/확장용)
export { COMPONENT_REGISTRY }

export default memo(VisualBlockRenderer)
