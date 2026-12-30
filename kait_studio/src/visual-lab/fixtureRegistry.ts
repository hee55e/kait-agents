import type {
  ObservedExternalActorSessionActivityItem,
  WorkerSessionActivityItem,
} from '../components/chat/sessionActivity'
import {
  buildSessionCollaborationEntities,
  type SessionCollaborationEntity,
  type SessionObservationPresentation,
} from '../components/sidebar/aiSessions/sessionCollaborationModel'
import type { RootAppearanceOptions, RootLocale } from '../bootstrap/applyRootAppearance'
import type { ThemeMode } from '../theme/themeContract'

const SESSION_ID = 'visual-lab-session-collaboration'

const observedExternalActors: ObservedExternalActorSessionActivityItem[] = [
  {
    id: 'external-product-owner',
    name: 'Product owner',
    lastSeenAt: '2026-08-06T06:00:00.000Z',
    lastMessageOrder: 41,
  },
  {
    id: 'external-reviewer',
    name: 'Release reviewer',
    lastSeenAt: '2026-08-06T06:01:00.000Z',
    lastMessageOrder: 42,
  },
]

const workerNames = [
  'Viewport Architect',
  'Browser Architect',
  'Corpus Architect',
  'Context Architect',
  'Session Architect',
  'Trigger Architect',
  'Voice Architect',
  'Graph Architect',
  'Independent Auditor',
] as const

const workerStatuses = [
  'running',
  'completed',
  'terminal_unread',
  'seen',
  'blocked',
  'delivered',
  'failed',
  'cancelled',
  'completed',
] as const

const workers: WorkerSessionActivityItem[] = workerNames.map((workerAiName, index) => ({
  id: `worker-${index + 1}`,
  parentSessionId: SESSION_ID,
  childSessionId: `visual-lab-worker-session-${index + 1}`,
  childSessionKey: `visual-lab-worker-key-${index + 1}`,
  ticketId: `visual-lab-ticket-${index + 1}`,
  executionId: `visual-lab-execution-${index + 1}`,
  workerAiId: `visual-lab-worker-ai-${index + 1}`,
  workerAiName,
  workerProfileImageUrl: null,
  status: workerStatuses[index],
  unread: workerStatuses[index] === 'terminal_unread',

  coordinationKind: 'independent',
  coordinationStatus: null,
  coordinationPhase: null,
  coordinationActive: false,
  coordinationLabel: null,
  trackingLabel: `Fixture worker ${index + 1}`,
  summary: 'Deterministic Visual Lab collaboration fixture',
  lastEventAt: `2026-08-06T06:${String(index + 10).padStart(2, '0')}:00.000Z`,
}))

function createEntities(): SessionCollaborationEntity[] {
  return buildSessionCollaborationEntities({
    owner: {
      id: 'visual-lab-owner',
      name: 'KAIT Owner',
      profileImageUrl: null,
    },
    sessionAI: {
      id: 'visual-lab-resident-ai',
      name: 'Aria',
      profileImageUrl: null,
    },
    observedExternalActors,
    workers,
    workerFallbackName: 'Worker AI',
  })
}

export type VisualLabFixtureId =
  | 'collaboration-collapsed-dark-ko'
  | 'collaboration-expanded-many-dark-ko'
  | 'collaboration-load-more-light-en'
  | 'collaboration-narrow-sidebar-dark-en'
  | 'ai-identity-avatar-soft-shell-dark-en'
  | 'tool-policy-popover-dark-en'
  | 'browser-auth-chat-light-ko'
  | 'markdown-table-dark-ko'
  | 'markdown-table-light-ko'
  | 'markdown-table-mobile-dark-ko'
  | 'kait-ui-card-light-ko'
  | 'kait-ui-card-dark-ko'

interface VisualLabFixtureBase {
  id: VisualLabFixtureId
  title: string
  description: string
  frameWidth: number
  frameHeight: number
  locale: RootLocale
  theme: ThemeMode
  appearance: RootAppearanceOptions
}

export interface VisualLabCollaborationFixture extends VisualLabFixtureBase {
  kind: 'collaboration'
  sessionId: string
  sessionName: string
  initialExpanded: boolean
  initialVisibleCount?: number
  entities: SessionCollaborationEntity[]
  observation: SessionObservationPresentation
}

export interface VisualLabAIIdentityAvatarFixture extends VisualLabFixtureBase {
  kind: 'ai-identity-avatar'
}

export interface VisualLabToolPolicyFixture extends VisualLabFixtureBase {
  kind: 'tool-policy'
}

export interface VisualLabMarkdownTableFixture extends VisualLabFixtureBase {
  kind: 'markdown-table'
  markdown: string
  /** Simulates the narrow mobile chat column instead of a desktop reading measure. */
  narrow?: boolean
}

export interface VisualLabUiSurfaceFixture extends VisualLabFixtureBase {
  kind: 'kait-ui'
  /** The fence body a model would write: one self-contained HTML fragment. */
  code: string
}

export type VisualLabFixture = VisualLabCollaborationFixture | VisualLabAIIdentityAvatarFixture | VisualLabToolPolicyFixture | VisualLabMarkdownTableFixture | VisualLabUiSurfaceFixture | (VisualLabFixtureBase & { kind: 'browser-auth-chat' })

const notObserving: SessionObservationPresentation = {
  state: 'not_observing',
  canStart: true,
  canStop: false,
  canMarkSeen: false,
}

const observing: SessionObservationPresentation = {
  state: 'observing',
  canStart: false,
  canStop: true,
  canMarkSeen: false,
}

const attention: SessionObservationPresentation = {
  state: 'attention',
  canStart: false,
  canStop: false,
  canMarkSeen: true,
}

function appearance(theme: ThemeMode, locale: RootLocale): RootAppearanceOptions {
  return {
    themePreference: theme,
    theme,
    texture: 'clean',
    colorStyle: theme === 'dark' ? 'classic' : 'daylight',
    effect: 'none',
    font: 'inter',
    fontSizePx: 13,
    background: {
      type: 'none',
      url: '',
      opacity: 1,
      brightness: 1,
      blur: 0,
    },
    accent: 'blue',
    customAccent: '#3B82F6',
    locale,
    useStoredDiffAppearance: false,
  }
}

const MARKDOWN_TABLE_FIXTURE_SOURCE = [
  '## 표 렌더링 기준',
  '',
  '기본 마크다운 표와 정렬·인라인 서식이 한 화면에서 같이 판정되어야 한다.',
  '',
  '| 모델 | 주요 특징 | 속도 | 활용 분야 |',
  '| --- | --- | --- | --- |',
  '| GPT | 범용 추론 및 도구 활용 | 빠름 | 에이전트, 코딩 |',
  '| Claude | 문맥 이해 및 문서 작성 | 보통 | 분석, 개발 |',
  '| Gemini | 멀티모달 처리 | 빠름 | 이미지, 영상 |',
  '| Grok | 실시간 정보 활용 | 빠름 | 검색, 리서치 |',
  '| DeepSeek | 효율적인 추론 | 보통 | 수학, 프로그래밍 |',
  '',
  '## 정렬과 인라인 서식',
  '',
  '| ID | 컴포넌트 | 버전 | 상태 | 실행 시간 |',
  '| :--- | :--- | ---: | :---: | ---: |',
  '| 001 | `Graph Executor` | v2.4.1 | 정상 | 124ms |',
  '| 002 | `LLM Processor` | v3.1.0 | 정상 | 842ms |',
  '| 003 | `Context Manager` | v1.8.2 | **정상** | 32ms |',
  '',
  '## 좁은 폭과 긴 셀',
  '',
  '| 항목 | 설명 |',
  '| --- | --- |',
  '| 캐시 | 컨텍스트 조립 순서가 바뀌면 캐시가 깨지므로 필터 순서를 고정한다. |',
  '| 재개 | 재시작 이후 자동 재개가 정상 경로이며 interrupted 표지는 실패가 아니다. |',
].join('\n')

// A card the way a model actually writes one: self-contained, drawing its own surface from the
// declared tokens. This is the shape the host must not wrap in a second frame — the fixture exists
// so the absence of host chrome is observable rather than asserted.
const KAIT_UI_FIXTURE_SOURCE = `<div style="border-radius:16px;border:1px solid var(--kait-border);background:var(--kait-surface);padding:16px;display:grid;gap:12px;font-family:inherit">
  <div style="display:flex;align-items:baseline;justify-content:space-between;gap:12px">
    <strong style="font-size:14px">볼륨 조절</strong>
    <span style="font-size:12px;color:var(--kait-muted)">30%</span>
  </div>
  <input type="range" min="0" max="100" value="30" style="width:100%;accent-color:var(--kait-accent)">
  <button type="button" style="justify-self:end;border:0;border-radius:999px;background:var(--kait-accent);color:#fff;padding:6px 14px;font-size:12px;font-weight:600">적용</button>
</div>`

function kaitUiFixture(theme: ThemeMode, locale: RootLocale): VisualLabUiSurfaceFixture {
  return {
    kind: 'kait-ui',
    id: theme === 'dark' ? 'kait-ui-card-dark-ko' : 'kait-ui-card-light-ko',
    title: `kait-ui card · ${theme} · ko`,
    description: 'Production UiSurface around a model-authored fragment. The host must add no border, background or radius of its own — the card is the surface.',
    frameWidth: 760,
    frameHeight: 420,
    locale,
    theme,
    appearance: appearance(theme, locale),
    code: KAIT_UI_FIXTURE_SOURCE,
  }
}

function markdownTableFixture(theme: ThemeMode, locale: RootLocale): VisualLabMarkdownTableFixture {
  return {
    kind: 'markdown-table',
    id: theme === 'dark' ? 'markdown-table-dark-ko' : 'markdown-table-light-ko',
    title: `Markdown table · ${theme} · ko`,
    description: 'Production MarkdownRenderer table surface: horizontal rules only, no nested card, no vertical dividers, alignment honored.',
    frameWidth: 760,
    frameHeight: 700,
    locale,
    theme,
    appearance: appearance(theme, locale),
    markdown: MARKDOWN_TABLE_FIXTURE_SOURCE,
  }
}

const shared = {
  kind: 'collaboration' as const,
  sessionId: SESSION_ID,
  sessionName: 'HITL architecture review',
  frameHeight: 620,
  entities: createEntities(),
} as const

export const VISUAL_LAB_FIXTURES: readonly VisualLabFixture[] = [
  {
    ...shared,
    id: 'collaboration-collapsed-dark-ko',
    title: 'Collaboration · collapsed · dark · ko',
    description: 'Default collapsed disclosure with thirteen participants.',
    frameWidth: 304,
    locale: 'ko',
    theme: 'dark',
    initialExpanded: false,
    observation: notObserving,
    appearance: appearance('dark', 'ko'),
  },
  {
    ...shared,
    id: 'collaboration-expanded-many-dark-ko',
    title: 'Collaboration · expanded many · dark · ko',
    description: 'Expanded disclosure with an independently scrolling participant list.',
    frameWidth: 304,
    locale: 'ko',
    theme: 'dark',
    initialExpanded: true,
    observation: observing,
    appearance: appearance('dark', 'ko'),
  },
  {
    ...shared,
    id: 'collaboration-load-more-light-en',
    title: 'Collaboration · load more · light · en',
    description: 'Eight visible participants followed by the production load-more action.',
    frameWidth: 304,
    locale: 'en',
    theme: 'light',
    initialExpanded: true,
    observation: attention,
    appearance: appearance('light', 'en'),
  },
  {
    ...shared,
    id: 'collaboration-narrow-sidebar-dark-en',
    title: 'Collaboration · narrow sidebar · dark · en',
    description: 'A 232px component frame used independently from the browser viewport.',
    frameWidth: 232,
    locale: 'en',
    theme: 'dark',
    initialExpanded: true,
    observation: notObserving,
    appearance: appearance('dark', 'en'),
  },
  {
    kind: 'browser-auth-chat',
    id: 'browser-auth-chat-light-ko',
    title: '채팅에서 로그인 · 인증번호',
    description: '가상 데이터 전용. 로그인 → 인증번호 재시도 → 자동 재개 상태를 확인합니다.',
    frameWidth: 400,
    frameHeight: 615,
    locale: 'ko',
    theme: 'light',
    appearance: appearance('light', 'ko'),
  },
  {
    kind: 'tool-policy',
    id: 'tool-policy-popover-dark-en',
    title: 'TRACE tool policy · dark · en',
    description: 'Production tool icon and current-session policy popover with pending-HITL safety copy.',
    frameWidth: 420,
    frameHeight: 460,
    locale: 'en',
    theme: 'dark',
    appearance: appearance('dark', 'en'),
  },
  {
    kind: 'ai-identity-avatar',
    id: 'ai-identity-avatar-soft-shell-dark-en',
    title: 'AI identity avatar · Soft Shell · dark · en',
    description: 'Production Soft Shell owner across optical sizes and wrappers, including an unchanged 32px Favorite beside the scoped 24px AI Instances tree image/fallback pair.',
    frameWidth: 760,
    frameHeight: 720,
    locale: 'en',
    theme: 'dark',
    appearance: appearance('dark', 'en'),
  },
  kaitUiFixture('light', 'ko'),
  kaitUiFixture('dark', 'ko'),
  markdownTableFixture('dark', 'ko'),
  markdownTableFixture('light', 'ko'),
  {
    ...markdownTableFixture('dark', 'ko'),
    id: 'markdown-table-mobile-dark-ko',
    title: 'Markdown table · mobile 390 · dark · ko',
    description: 'Same table surface inside the real mobile chat column width, where horizontal scrolling must stay owned by the table region.',
    frameWidth: 390,
    frameHeight: 820,
    narrow: true,
  },
]

export const DEFAULT_VISUAL_LAB_FIXTURE_ID: VisualLabFixtureId = VISUAL_LAB_FIXTURES[0].id

const FIXTURE_BY_ID = new Map(VISUAL_LAB_FIXTURES.map((fixture) => [fixture.id, fixture]))

export function isVisualLabFixtureId(value: unknown): value is VisualLabFixtureId {
  return typeof value === 'string' && FIXTURE_BY_ID.has(value as VisualLabFixtureId)
}

export function getVisualLabFixture(id: VisualLabFixtureId): VisualLabFixture {
  return FIXTURE_BY_ID.get(id) as VisualLabFixture
}

export function parseVisualLabFixtureId(search: string): VisualLabFixtureId {
  const requested = new URLSearchParams(search).get('fixture')
  return isVisualLabFixtureId(requested) ? requested : DEFAULT_VISUAL_LAB_FIXTURE_ID
}
