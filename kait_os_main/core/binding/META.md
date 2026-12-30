# Binding Domain Meta-Cognition

## Intent: 환경 맥락과 AI 모델 간의 통신 규격 일원화
브라우저, 터미널 등 서로 다른 뷰포트(Viewport)의 물리적 상태를 AI가 수용 가능한 논리적 프롬프트로 변환하고, 모델의 응답을 다시 환경에 적합한 실행 데이터로 정규화하는 것이 본 모듈의 핵심 존재 이유입니다.

## Linkage: 내부 모듈 간 의존 관계
본 도메인은 외부 데이터가 유입되어 지능을 거쳐 다시 외부로 나가는 통로이며, 다음과 같이 연결됩니다.

- **[Inbound] `request.py`**: 외부 클라이언트(Browser Extension 등)로부터 `BindingRequest`를 수신합니다.
- **[Orchestration] `service.py`**: 도메인의 Entry Point입니다. `logic.py`를 호출하여 실행 인프라를 조율하고 최종적으로 `result.py` 규격의 데이터를 반환합니다.
- **[Intelligence Integration] `logic.py`**: `prompts/assembler.py`를 호출하여 뷰포트별 특화 프롬프트를 획득합니다. 이후 `CognitiveOrchestratorService`를 통해 AI 모델을 실행합니다.
- **[Outbound] `result.py`**: AI가 생성한 비정형 텍스트를 `BindingResult`로 정규화하여 뷰포트가 즉시 처리 가능한 형태(Action/Fill)로 추출합니다.

## Connection: 시스템 외부 환경과의 접점
- **Viewport Agnostic**: viewport owner는 `ViewportContextEnvelope`를 author하고, `context.py`의 `BindingContext`는 prompt 조합을 위한 compat projection으로만 사용됩니다.
- **Isolation**: JavaScript(`scripts.py`)나 특정 뷰포트 전용 규칙(`rules.py`)은 `prompts/` 하위 디렉토리에 격리되어, 코어 로직(`logic.py`, `service.py`)을 수정하지 않고도 새로운 환경을 추가할 수 있는 구조를 유지합니다.

## Constraints: 논리적 제약
- **Format Integrity**: 모든 뷰포트 데이터는 `ViewportContextEnvelope` 단일 owner로 전달되고, `BindingContext`는 prompt consumer projection으로만 파생됩니다. (직접적인 프롬프트 조작 금지)
- **Lazy Specialization**: 환경 특화 로직은 `assembler.py` 호출 시점에만 결합되며, 그 외의 전 과정에서 데이터는 범용적인 상태를 유지해야 합니다.

---
*Reference: [KAIT Meta-Documentation Protocol]*
