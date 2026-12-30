# UTCP Tool Surface Guide

**Version**: 1.0  
**Purpose**: 원자적 도구와 통합 액션 도구를 같은 축에서 섞지 않고, 각자의 임무에 맞는 표면을 설계하기 위한 운영 규칙.

이 문서는 "도구를 몇 개 만들 것인가"보다 **어떤 표면을 누구에게 노출할 것인가**를 다룬다.

---

## 0. Canonical Terms

### 0.1 Atomic Tool

- 하나의 low-level primitive를 수행하는 도구
- 우선순위: **원자성 + 정밀 제어**
- 핵심 품질 기준: **primitive atomicity**

예:
- `read_file`
- `write_file`
- `edit_file`
- `move_file`

### 0.2 Unified Action Tool

- 기존 원자적 도구를 행동 문법으로 압축한 도구
- 우선순위: **행동 문법 + 표면 하이진**
- 핵심 품질 기준: **action atomicity**

예:
- `file_ops(action=read|write|edit|move|copy|delete|mkdir|stat)`

### 0.3 Hygiene

- 하이진은 unified 전용 미덕이 아니다.
- atomic/unified 모두에 공통으로 필요하다.

최소 하이진:
- 공개 계약이 작고 예측 가능하다
- 설명이 내부 구현을 누설하지 않는다
- 공통 옵션은 한 곳에서만 소유한다
- 실패 시 다음 행동이 떠오르는 힌트가 있다
- manual / runtime / callable projection / display projection이 같은 계약을 말한다

---

## 1. The Real Split

이 구분은 단순히 `atomicity vs hygiene`가 아니다.

정확한 대비는 아래와 같다.

| 축 | Atomic Tool | Unified Action Tool |
|---|---|---|
| 사고 단위 | tool selection | action selection |
| 원자성 | primitive atomicity | action atomicity |
| 최우선 목표 | 정밀 제어 | 인지 압축 |
| 적합한 주체 | executor / specialist AI | orchestrator / main AI |
| 실패 복구 방식 | 파라미터 수술 | 다음 행동 재개 |

핵심은 다음 한 줄이다.

- atomic tool은 **정밀한 수술 도구**
- unified action tool은 **행동 언어 인터페이스**

---

## 2. Decision Rule

새 표면을 설계할 때 먼저 결정한다.

### 2.1 Atomic Tool이 맞는 경우

- low-level knob 자체가 작업 의미를 결정할 때
- edge case 제어가 가치의 대부분일 때
- executor가 반복적으로 같은 primitive를 직접 호출할 때
- 행동 문법으로 압축하면 오히려 의미가 흐려질 때

### 2.2 Unified Action Tool이 맞는 경우

- 메인 AI가 먼저 "무엇을 할지"를 결정해야 할 때
- 기존 atomic tool들이 이미 성숙하고 안정적일 때
- 같은 도메인에서 반복되는 행동 패턴을 하나의 action grammar로 묶을 수 있을 때
- 도구 수를 줄이는 것이 아니라 **도구 선택 비용**을 줄이는 것이 목표일 때

### 2.3 만들면 안 되는 경우

- atomic tool의 모든 knob를 그대로 싣는 wrapper
- 내부 상태 API를 public tool로 노출하는 표면
- alias와 fallback를 쌓아 compatibility bag이 되는 설계
- main AI에게 unified와 atomic 세트를 동시에 대량 노출하는 구성

---

## 3. Public Surface Rule

### 3.1 Atomic Tool

- primitive별로 정확한 의미를 소유한다
- low-level knob를 숨기지 않는다
- 대신 다른 primitive의 필드를 절대 섞지 않는다

### 3.2 Unified Action Tool

- 공개 표면은 **행동 핵심 인자만** 남긴다
- 공통 설정은 `options` 같은 한 경로에 수렴한다
- semantic arg는 강하게 typed하고, non-semantic knob는 aggressively 제거한다
- public enum은 canonical action만 유지하고, alias는 runtime normalize만 허용한다

좋은 unified tool 예시:

```json
{
  "action": "edit",
  "path": "src/app.py",
  "edits": [
    { "oldText": "DEBUG = False", "newText": "DEBUG = True" }
  ],
  "options": {
    "output": { "view": "compact" }
  }
}
```

나쁜 unified tool 예시:

- root-level legacy alias 유지
- branch마다 다른 공통 옵션 재정의
- expert-only debug knobs 공개
- batch/transaction/intent inference를 한 표면에 섞기

---

## 4. Build Rule For Unified Tools

통합형은 새 엔진이 아니라 **얇은 action router**여야 한다.

### 4.1 Required Build Order

1. 기존 public atomic tool/handler를 먼저 확인한다.
2. 중복 구현이 아니라 재사용 가능한 owner를 찾는다.
3. public action grammar를 manifest에 먼저 고정한다.
4. runtime은 action normalize / validation / routing / summary만 맡긴다.
5. permission / summary / display / callable projection까지 같은 계약으로 검증한다.

### 4.2 Hard Rules

- 기존 domain logic 재구현 금지
- shared envelope 우회 금지
- ACL / allowed directory / approval policy 우회 금지
- hidden fallback 추가 금지
- public contract 복제 상수 금지

### 4.3 Shared Owner Rule

unified tool이 새로 소유해도 되는 것은 아래뿐이다.

- canonical action enum
- action alias normalize
- action -> handler routing
- action -> summary / hint formatting
- minimal shared options

unified tool이 소유하면 안 되는 것:

- 기존 domain 로직
- low-level filesystem/service semantics
- category-wide envelope
- provider-specific fallback

---

## 5. Main AI vs Executor AI

도구 설계와 노출 정책은 같이 움직여야 한다.

### 5.1 Main AI / Orchestrator

기본 노출:
- unified action tool
- 최소 탐색 도구

예:
- `file_ops`
- `glob`
- `grep`
- `list_directory`

### 5.2 Executor / Specialist AI

기본 노출:
- atomic tool
- 세밀한 제어가 가능한 전문가 표면

예:
- `read_file`
- `write_file`
- `edit_file`
- `move_file`
- `delete_file`

### 5.3 금지

- orchestrator에 unified와 atomic를 대량 동시 노출
- unified tool의 성공률이 낮다고 atomic knob를 계속 public에 끌어올리는 것

문제는 도구 수가 아니라 **역할 혼합**이다.

---

## 6. Output Rule

### 6.1 Atomic Tool

- primitive 결과를 자세히 돌려줄 수 있다
- 단, shared envelope는 유지한다

### 6.2 Unified Action Tool

- output은 "도구 결과"보다 "행동 결과"에 가깝게 보여야 한다
- 최소 권장 필드:
  - `success`
  - `action`
  - `summary`
  - `error_code`
  - `error_message`
  - `hint`
  - `data`
  - `meta`

핵심은 메인 AI가 먼저 아래를 빠르게 읽게 하는 것이다.

- 내가 방금 무슨 행동을 했는가
- 결과가 한 줄로 어떤 상태인가
- 실패했다면 다음에 뭘 해야 하는가

---

## 7. Documentation Rule

설명문은 구현 lineage가 아니라 사용 판단을 도와야 한다.

설명문이 답해야 하는 질문은 세 개뿐이다.

1. 언제 이 도구를 쓰는가
2. 어떤 action을 고르면 되는가
3. 첫 호출에서 실수하기 쉬운 최소 주의사항이 무엇인가

설명문에 넣지 말 것:

- wrapper / handler lineage
- internal state topology
- "strictly separated by action" 같은 구현 철학 문장
- known-path / lifecycle handler 같은 제작자 메모

---

## 8. Completion Checklist

통합형을 깔끔하게 끝내려면 아래를 모두 green으로 만들어야 한다.

### 8.1 Contract

- public enum이 canonical action만 포함하는가
- 공통 옵션이 한 곳에서만 선언되는가
- branch별 semantic arg가 strong typing을 유지하는가
- root-level legacy alias를 제거했는가

### 8.2 Runtime

- existing public handler를 재사용하는가
- action normalize와 routing만 담당하는가
- action-specific summary와 hint가 있는가
- fail-closed permission mapping이 있는가

### 8.3 Surface Consistency

- manual
- callable schema
- runtime envelope
- display projection

위 네 면이 같은 계약을 말하는가

### 8.4 Exposure

- main AI에는 unified-first
- executor에는 atomic-first
- 두 계층을 동시에 섞어 노출하지 않는가

---

## 9. Short Rule Of Thumb

- atomic tool은 **primitive를 정확하게 수행**하면 된다
- unified action tool은 **메인 AI가 행동을 선택하기 쉽게 만들어야** 한다

즉, unified tool의 승리 조건은

- 더 많은 기능
- 더 많은 knob
- 더 복잡한 fallback

이 아니라,

- 더 작은 표면
- 더 강한 행동 문법
- 더 높은 첫 호출 성공률

이다.
