# Pipeline Filter

## 개요

Graph 파이프라인의 프로세서 간 **가시성 제어** 필터입니다. 이전 단계들의 출력을 **텍스트 요약** 형태로 System Prompt에 제공합니다.

## 위치
- **카테고리**: System Prompt Parts
- **출력**: generic_text (텍스트 요약)

## 역할

각 프로세서가 파이프라인의 이전 단계 출력을 얼마나 볼 수 있는지 제어합니다.

## 가시성 모드

| 모드 | 설명 | 사용 시나리오 |
|-----|------|-------------|
| `all` | 모든 이전 단계 보기 | Final 노드, 디버깅 |
| `previous_only` | 직전 단계만 | Intermediate 노드 (기본값) |
| `true_only` | share_context=true인 단계만 + 직전 | 선택적 협업 |
| `none` | 아무것도 안 봄 | Entry 노드, 독립 실행 |

## 사용처

### ✅ 적합한 경우
- Graph Final 노드 - 전체 파이프라인 종합 (텍스트 요약)
- 디버깅 시 전체 흐름 확인

### ❌ 부적합한 경우
- Graph Intermediate 노드 - `previous_node_output_filter` 사용 (User Prompt 위치)
- 대화형 AI - `chat_history_filter` 사용
- 멀티모달 히스토리 필요 시 - `pipeline_history_filter` (history_parts) 사용

## vs Pipeline History Filter

| 특징 | Pipeline Filter | Pipeline History Filter |
|-----|----------------|------------------------|
| **위치** | system_prompt_parts | history_parts |
| **출력** | 텍스트 요약 | 메시지 배열 |
| **멀티모달** | ❌ | ✅ 이미지, 파일 |
| **용도** | 가시성 제어 | 순차 히스토리 |

## 설정

프로세서 config에서 설정:

```python
config = {
    "context_visibility": {
        "mode": "all",  # 가시성 모드
        "show_processor_outputs": True,  # 이 필터 활성화
        "show_tool_calls": False  # 도구 메타데이터 숨김
    }
}
```

## SDK 템플릿

```python
from kait_sdk.templates import create_graph_final_processor

# Pipeline Filter 자동 활성화
reporter = create_graph_final_processor(
    name="Reporter",
    system_prompt="Generate report",
    include_full_history=True  # ← pipeline_filter 사용
)
```

## 참고
- [Pipeline History Filter](../../history_parts/base/pipeline_history_filter/) - 멀티모달 히스토리
- [Previous Node Output Filter](../../user_prompt_parts/base/previous_node_output_filter/) - 직전 노드 출력
