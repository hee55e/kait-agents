# Registry Package

채팅 블록 템플릿 레지스트리의 내부 구현 패키지입니다.

## 구조

- `index.ts`: 외부에서 사용하는 레지스트리 퍼사드(singleton)
- `types.ts`: 레지스트리 계약 타입
- `imports.ts`: `import.meta.glob` 기반 소스 수집(SSOT)
- `manifests.ts`: manifest 정규화/매핑
- `routing.ts`: 템플릿 선택 규칙
- `components.ts`: 컴포넌트 로딩/캐시/프리로드
- `debug.ts`: 로그 정책/출력 게이트

## 경계 규칙

- 외부 모듈은 `../registry.ts`(shim)만 import한다.
- `registry/*` 내부 구현 모듈 직접 import는 패키지 내부에서만 허용한다.
- 새 규칙 추가 시 `routing.test.ts` 또는 `components.test.ts` 또는 `manifests.test.ts`에 계약 테스트를 함께 추가한다.
- 로그 정책 변경 시 `debug.test.ts`에 게이트 조건 테스트를 함께 추가한다.
