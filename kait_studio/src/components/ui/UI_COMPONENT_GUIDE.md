# KAIT Studio UI Component Library

> **"일관성 있고 세련된 UI를 위한 표준 컴포넌트 모음"**

이 문서는 KAIT Studio의 UI 컴포넌트 라이브러리 사용법을 설명합니다.

---

## 1. 설치 및 사용

모든 컴포넌트는 `@/components/ui`에서 import할 수 있습니다:

```jsx
import { Button, Card, Modal, Input, Badge } from '@/components/ui'

// 또는 개별 import
import { Button, IconButton } from '@/components/ui/Button'
```

---

## 2. 컴포넌트 목록

### 2.1 Button

표준 버튼 컴포넌트입니다.

```jsx
// 기본 사용
<Button variant="primary">Primary Button</Button>
<Button variant="secondary">Secondary Button</Button>
<Button variant="ghost">Ghost Button</Button>
<Button variant="danger">Danger Button</Button>
<Button variant="success">Success Button</Button>

// 크기
<Button size="xs">Extra Small</Button>
<Button size="sm">Small</Button>
<Button size="md">Medium (default)</Button>
<Button size="lg">Large</Button>

// 아이콘 포함
<Button icon={<Plus size={16} />}>Add Item</Button>
<Button icon={<ArrowRight size={16} />} iconPosition="right">Next</Button>

// 상태
<Button loading>Loading...</Button>
<Button disabled>Disabled</Button>
<Button fullWidth>Full Width</Button>
```

**Props:**
| Prop | Type | Default | Description |
|------|------|---------|-------------|
| variant | 'primary' \| 'secondary' \| 'ghost' \| 'danger' \| 'success' | 'secondary' | 버튼 스타일 |
| size | 'xs' \| 'sm' \| 'md' \| 'lg' | 'md' | 버튼 크기 |
| icon | ReactNode | - | 아이콘 |
| iconPosition | 'left' \| 'right' | 'left' | 아이콘 위치 |
| loading | boolean | false | 로딩 상태 |
| disabled | boolean | false | 비활성화 |
| fullWidth | boolean | false | 전체 너비 |

### 2.2 IconButton

아이콘만 있는 버튼입니다.

```jsx
<IconButton icon={<Settings size={18} />} />
<IconButton icon={<X size={18} />} size="sm" />
<IconButton icon={<Check size={18} />} active />
<IconButton icon={<Trash size={18} />} variant="danger" />
```

**Props:**
| Prop | Type | Default | Description |
|------|------|---------|-------------|
| icon | ReactNode | required | 아이콘 |
| size | 'xs' \| 'sm' \| 'md' \| 'lg' | 'md' | 크기 |
| variant | 'default' \| 'danger' | 'default' | 스타일 |
| active | boolean | false | 활성화 상태 |

---

### 2.3 Card

콘텐츠 컨테이너입니다.

```jsx
// 기본 사용
<Card>Basic Card Content</Card>

// 변형
<Card variant="outlined">Outlined</Card>
<Card variant="filled">Filled</Card>
<Card variant="glass">Glass Effect</Card>

// Hoverable
<Card hoverable onClick={handleClick}>Click me</Card>

// 패딩 조절
<Card padding="none">No Padding</Card>
<Card padding="lg">Large Padding</Card>

// 구조화된 카드
<Card>
  <CardHeader actions={<IconButton icon={<MoreVertical />} />}>
    <CardTitle>Card Title</CardTitle>
  </CardHeader>
  <CardContent>
    <CardDescription>Description text</CardDescription>
    {/* Content */}
  </CardContent>
  <CardFooter>
    <Button variant="ghost">Cancel</Button>
    <Button variant="primary">Confirm</Button>
  </CardFooter>
</Card>
```

---

### 2.4 Input

폼 입력 컴포넌트입니다.

```jsx
// 기본 Input
<Input placeholder="Enter text..." />
<Input label="Email" type="email" required />
<Input error="Invalid email" helper="We'll never share your email" />

// 아이콘 포함
<Input leftIcon={<Mail size={16} />} placeholder="Email" />
<Input type="password" />  // 자동으로 show/hide 아이콘 추가

// 크기
<Input size="sm" />
<Input size="lg" />

// SearchInput
<SearchInput
  value={search}
  onChange={(e) => setSearch(e.target.value)}
  onClear={() => setSearch('')}
  placeholder="Search..."
/>

// Select
<Select label="Country">
  <option value="">Select...</option>
  <option value="kr">Korea</option>
  <option value="us">USA</option>
</Select>

// Textarea
<Textarea label="Description" rows={5} />

// Checkbox & Toggle
<Checkbox label="Remember me" />
<Toggle label="Enable notifications" checked={enabled} onChange={setEnabled} />
```

---

### 2.5 Modal

포털 기반 모달입니다.

```jsx
// 간단한 모달
<Modal open={isOpen} onClose={handleClose} title="Settings">
  <ModalBody>
    <p>Modal content here</p>
  </ModalBody>
  <ModalFooter>
    <Button onClick={handleClose}>Cancel</Button>
    <Button variant="primary" onClick={handleSave}>Save</Button>
  </ModalFooter>
</Modal>

// 크기 조절
<Modal size="sm" />  // xs, sm, md, lg, xl, 2xl, 3xl, 4xl, full
<Modal size="full" />  // 전체 화면

// 블러 배경
<Modal blur />

// ConfirmDialog
<ConfirmDialog
  open={isOpen}
  onClose={handleClose}
  onConfirm={handleDelete}
  title="Delete Item"
  message="Are you sure you want to delete this item?"
  variant="danger"
  icon={<AlertTriangle size={24} />}
/>
```

---

### 2.6 ConfirmModal (확인 모달)

범용 확인 모달입니다. `components/ui/ConfirmModal.tsx`에서 import합니다.

```tsx
import { ConfirmModal, useConfirm } from '@/components/ui'

// 기본 사용
<ConfirmModal
  open={isOpen}
  onClose={handleClose}
  onConfirm={handleConfirm}
  title="확인"
  message="계속하시겠습니까?"
/>

// Variants (danger, warning, info, success, default)
<ConfirmModal variant="danger" title="삭제" message="정말 삭제하시겠습니까?" />
<ConfirmModal variant="warning" title="주의" message="변경사항이 손실됩니다." />
<ConfirmModal variant="info" title="알림" message="새로운 업데이트가 있습니다." />
<ConfirmModal variant="success" title="완료" message="저장되었습니다." hideCancel />

// "다시 묻지 않기" 체크박스
<ConfirmModal storageKey="delete-processor" />

// 커스텀 아이콘
<ConfirmModal icon={<CustomIcon size={26} />} />

// 로딩 상태
<ConfirmModal loading />
```

**useConfirm Hook 사용:**
```jsx
const [confirm, modalProps] = useConfirm('delete-session')

const handleDelete = async () => {
  const confirmed = await confirm({
    title: '세션 삭제',
    message: '이 세션을 삭제하시겠습니까?',
    variant: 'danger',
    confirmText: '삭제',
  })
  if (confirmed) {
    // 삭제 로직
  }
}

return (
  <>
    <button onClick={handleDelete}>삭제</button>
    <ConfirmModal {...modalProps} />
  </>
)
```

**Props:**
| Prop | Type | Default | Description |
|------|------|---------|-------------|
| open | boolean | false | 모달 열림 상태 |
| onClose | function | required | 닫기 콜백 |
| onConfirm | function | required | 확인 콜백 |
| title | string | '확인' | 제목 |
| message | string \| ReactNode | '계속하시겠습니까?' | 메시지 |
| confirmText | string | '확인' | 확인 버튼 텍스트 |
| cancelText | string | '취소' | 취소 버튼 텍스트 |
| variant | 'danger' \| 'warning' \| 'info' \| 'success' \| 'default' | 'default' | 스타일 변형 |
| storageKey | string | - | "다시 묻지 않기" 저장 키 |
| icon | ReactNode | - | 커스텀 아이콘 |
| loading | boolean | false | 로딩 상태 |
| hideCancel | boolean | false | 취소 버튼 숨김 |

---

### 2.7 Badge

상태, 카테고리 표시용 배지입니다.

```jsx
// 색상
<Badge>Default</Badge>
<Badge color="green">Success</Badge>
<Badge color="purple">AI</Badge>
<Badge color="red">Error</Badge>

// 아이콘 & 도트
<Badge icon={<Check size={12} />}>Verified</Badge>
<Badge dot dotColor="green">Online</Badge>

// 크기
<Badge size="xs">XS</Badge>
<Badge size="lg">Large</Badge>

// StatusBadge
<StatusBadge status="active" />
<StatusBadge status="pending" />
<StatusBadge status="error" label="Failed" />

// ProviderBadge
<ProviderBadge provider="openai" />
<ProviderBadge provider="anthropic" />

// CountBadge
<CountBadge count={5} />
<CountBadge count={150} max={99} />  // "99+"
```

---

### 2.8 Tooltip

호버시 나타나는 툴팁입니다.

```jsx
<Tooltip content="This is a tooltip">
  <button>Hover me</button>
</Tooltip>

// 위치
<Tooltip content="Top" placement="top" />
<Tooltip content="Bottom" placement="bottom" />
<Tooltip content="Left" placement="left" />
<Tooltip content="Right" placement="right" />

// 딜레이
<Tooltip content="Delayed" delay={500} />
```

---

### 2.9 Tabs

탭 네비게이션입니다.

```jsx
<Tabs defaultValue="tab1">
  <TabsList>
    <TabsTrigger value="tab1">General</TabsTrigger>
    <TabsTrigger value="tab2" icon={<Settings size={14} />}>Settings</TabsTrigger>
  </TabsList>
  <TabsContent value="tab1">General content</TabsContent>
  <TabsContent value="tab2">Settings content</TabsContent>
</Tabs>

// SimpleTabs (간단한 버전)
<SimpleTabs
  tabs={[
    { id: 'tab1', label: 'Tab 1', content: <div>Content 1</div> },
    { id: 'tab2', label: 'Tab 2', icon: <Icon />, content: <div>Content 2</div> },
  ]}
  defaultTab="tab1"
  onChange={(tabId) => console.log(tabId)}
/>
```

---

### 2.10 Loading & Skeleton

로딩 상태 표시입니다.

```jsx
// Spinner
<Spinner />
<Spinner size="lg" color="accent" />

// LoadingOverlay
<LoadingOverlay message="Loading data..." />

// LoadingText
<LoadingText>Processing...</LoadingText>

// Skeleton
<Skeleton width={200} height={20} />
<Skeleton variant="circle" size={40} />
<Skeleton variant="text" lines={3} />

// SkeletonCard & SkeletonList
<SkeletonCard />
<SkeletonList count={5} />
```

---

### 2.11 EmptyState

빈 상태 표시입니다.

```jsx
<EmptyState
  icon={<Inbox size={32} />}
  title="No items yet"
  description="Create your first item to get started"
  actionLabel="Create"
  onAction={handleCreate}
/>

// 또는 커스텀 액션
<EmptyState
  icon={<Search size={32} />}
  title="No results found"
  action={<Button variant="ghost">Clear filters</Button>}
/>

// 컴팩트 버전
<EmptyStateCompact icon={<Inbox size={20} />} message="No items" />
```

---

### 2.12 Divider

구분선입니다.

```jsx
<Divider />
<Divider orientation="vertical" />
<Divider label="OR" />
<Divider spacing="lg" />
```

---

## 3. CSS 유틸리티 클래스

`utilities.css`에서 제공하는 유틸리티 클래스입니다:

### 애니메이션
```css
.animate-fade-in       /* 페이드 인 */
.animate-fade-in-up    /* 페이드 인 + 위로 슬라이드 */
.animate-scale-in      /* 스케일 인 */
.animate-slide-in-right /* 오른쪽에서 슬라이드 */
.animate-pulse         /* 펄스 */
.animate-spin          /* 회전 */
.animate-glow          /* 글로우 효과 */
.animate-shake         /* 흔들림 (에러용) */
```

### 트랜지션
```css
.transition-fast       /* 빠른 전환 (100ms) */
.transition-normal     /* 일반 전환 (150ms) */
.transition-spring     /* 스프링 효과 */
```

### 인터랙티브 상태
```css
.hover-lift            /* 호버시 살짝 올라감 */
.hover-lift-lg         /* 호버시 더 많이 올라감 */
.hover-scale           /* 호버시 확대 */
.click-scale           /* 클릭시 축소 */
.focus-ring            /* 포커스 링 */
```

### 글래스 효과
```css
.glass-panel           /* 글래스 패널 */
.glass-panel-light     /* 라이트 글래스 */
.glass-panel-heavy     /* 헤비 글래스 */
```

### 글로우 효과
```css
.glow-accent           /* 액센트 글로우 */
.glow-purple           /* 퍼플 글로우 */
.glow-green            /* 그린 글로우 */
```

---

## 4. 디자인 토큰

`tokens.css`에서 정의된 CSS 변수를 사용합니다:

### 색상
```css
/* 배경 */
--bg-primary, --bg-secondary, --bg-tertiary
--bg-elevated, --bg-hover, --bg-active

/* 텍스트 */
--text-primary, --text-secondary, --text-muted

/* 액센트 */
--accent-primary, --accent-success, --accent-warning, --accent-error
```

### 간격
```css
--space-1 (4px), --space-2 (8px), --space-3 (12px), --space-4 (16px)
```

### 라디우스
```css
--radius-sm (4px), --radius-md (6px), --radius-lg (8px), --radius-xl (12px)
```

### 그림자
```css
--shadow-sm, --shadow-md, --shadow-lg, --shadow-xl
--shadow-glow, --glow-purple, --glow-green
```

### 트랜지션
```css
--duration-fast (100ms), --duration-normal (150ms), --duration-slow (200ms)
--ease-out-quart, --ease-out-expo, --ease-spring
```

### Z-Index Scale
```css
/* 레이어 계층 (낮음 → 높음) */
--z-base: 0        /* 기본 콘텐츠 */
--z-dropdown: 10   /* 드롭다운, 툴팁 */
--z-sticky: 20     /* 고정 헤더/사이드바 */
--z-overlay: 30    /* 반투명 오버레이 */
--z-modal: 40      /* 모달/다이얼로그 */
--z-popover: 50    /* 모달 위 팝오버 */
--z-tooltip: 60    /* 최상위 툴팁 */
```

**Tailwind 클래스 매핑:**
```jsx
// 권장: 시맨틱 z-index 사용
<div className="z-modal">...</div>
<div className="z-overlay">...</div>

// 또는 CSS 변수 직접 사용
<div style={{ zIndex: 'var(--z-modal)' }}>...</div>
```

**레이어 사용 가이드:**
| 레이어 | 용도 | 예시 |
|--------|------|------|
| `z-base` | 기본 콘텐츠 | 카드, 패널 |
| `z-dropdown` | 드롭다운 메뉴 | Select, Popover |
| `z-sticky` | 고정 요소 | 헤더, 탭바 |
| `z-overlay` | 반투명 배경 | 모달 배경 |
| `z-modal` | 모달 콘텐츠 | Modal, ConfirmDialog |
| `z-popover` | 모달 위 팝업 | Toast, Notification |
| `z-tooltip` | 최상위 힌트 | Tooltip |

---

## 5. 접근성

모든 컴포넌트는 접근성을 고려하여 설계되었습니다:

- **키보드 네비게이션**: 모든 인터랙티브 요소는 키보드로 접근 가능
- **포커스 상태**: 명확한 포커스 인디케이터
- **ARIA 속성**: 적절한 role, aria-label, aria-expanded 등 사용
- **모션 감소**: `prefers-reduced-motion` 미디어 쿼리 지원

```jsx
// ESC 키로 모달 닫기
<Modal closeOnEsc />

// 접근 가능한 아이콘 버튼
<IconButton icon={<X />} aria-label="Close" />
```

---

## 6. 테마 지원

모든 컴포넌트는 다크/라이트 테마 및 17가지 프리셋 액센트 색상 + 커스텀 컬러를 자동으로 지원합니다.

### 6.1 테마 전환

```jsx
// 테마는 <html> 요소의 data 속성으로 제어
document.documentElement.setAttribute('data-theme', 'light')
document.documentElement.setAttribute('data-accent', 'purple')
```

### 6.2 프리셋 액센트 컬러 (17개)

| Category | Colors |
|----------|--------|
| **Blues & Cyans** | `blue` (default), `sky`, `cyan`, `teal` |
| **Greens** | `emerald`, `lime` |
| **Yellows & Oranges** | `gold`, `amber`, `orange` |
| **Reds & Pinks** | `red`, `rose`, `pink` |
| **Purples** | `fuchsia`, `purple`, `violet`, `indigo` |
| **Neutrals** | `slate` |

```jsx
// 사용 예시
document.documentElement.setAttribute('data-accent', 'indigo')
```

### 6.3 커스텀 컬러

사용자가 직접 색상을 선택할 수 있습니다:

```jsx
// 커스텀 컬러 활성화
document.documentElement.setAttribute('data-accent', 'custom')

// CSS 변수로 컬러 설정
document.documentElement.style.setProperty('--custom-accent-color', '#FF6B6B')
document.documentElement.style.setProperty('--custom-accent-color-hover', 'color-mix(in srgb, #FF6B6B 85%, black)')
document.documentElement.style.setProperty('--custom-accent-color-muted', 'rgba(255, 107, 107, 0.15)')
document.documentElement.style.setProperty('--custom-accent-color-glow', 'rgba(255, 107, 107, 0.4)')
```

### 6.4 AccentColorPicker 컴포넌트

Header에서 사용되는 액센트 컬러 피커입니다:

```jsx
import AccentColorPicker from '@/components/ui/AccentColorPicker'

<AccentColorPicker className="ml-2" />
```

**Features:**
- 17개 프리셋 컬러 그리드
- Native color picker 통합 (브라우저 기본 컬러 피커)
- HEX 코드 직접 입력
- 빠른 선택 스와치
- localStorage 영속성 (`kait-accent-color`, `kait-custom-accent-color`)
- 리셋 버튼 (기본값: blue)

---

## 7. 마이그레이션 가이드

기존 코드에서 새 컴포넌트로 마이그레이션:

```jsx
// Before: 인라인 스타일 및 클래스
<button className="btn-primary px-4 py-2">Click</button>

// After: UI 컴포넌트 사용
<Button variant="primary">Click</Button>

// Before: 반복적인 모달 구조
<div className="modal-overlay">
  <div className="modal">...</div>
</div>

// After: Modal 컴포넌트 사용
<Modal open={isOpen} onClose={handleClose}>...</Modal>
```

---

## 8. 기여 가이드

새 컴포넌트 추가 시:

1. `components/ui/` 폴더에 컴포넌트 파일 생성
2. `components/ui/index.js`에 export 추가
3. CSS 클래스는 `components.css`의 기존 클래스 활용 또는 CSS 변수 사용
4. 이 문서에 사용법 추가
5. forwardRef 지원, memo 적용 권장

---

*Last updated: 2025-12*
