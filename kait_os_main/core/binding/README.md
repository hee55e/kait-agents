# Binding Engine

> **Overview**: Viewport and AI Instance Bidirectional Synchronization.
> **Scope**: 환경 상태의 입력 데이터 변환 및 모델 생성 결과의 액션 실행 제어.

## Mechanism

### 1. Data Flow & Synchronization
1. **Context Fetcher**: `BindingService` 기반 뷰포트 상태 및 포커스 데이터 수집.
2. **System Message Transformer**: `PromptAssembler`를 통한 수집 데이터의 모델용 규격화.
3. **Execution Dispatcher**: `BindingResult` 기반 생성 결과의 뷰포트 주입 및 명령 전달.

### 2. Core Components
- **`ViewportContextEnvelope` Owner**: Viewport가 author하고 `BindingRequest`가 저장하는 canonical context owner.
- **`BindingContext` Projection**: prompt 합성 시점에만 만드는 compat view.
- **`BindingService` Orchestrator**: `BindingRequest` 수신 및 전체 바인딩 프로세스 제어.
- **`BindingLogic` Definition**: 바인딩 모드별 프롬프트 합성 및 응답 파이프라인.

## Evolution Protocol
1. **State Mapping Spec**: 새 뷰포트의 `ViewportContextEnvelope.state` 및 `focus_element` authoring 규격.
2. **Scenario Definition**: 환경 특성별 분석 및 생성 로직 정의서.
3. **Payload Specification**: AI 출력의 환경별 실행 데이터 규격 정의 및 핸들러 연동.

---
*Reference: [KAIT Meta-Documentation Protocol]*
