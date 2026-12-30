# Pipeline History Filter

## 개요

Graph 파이프라인의 실행 히스토리를 **순차 배열**로 추적하는 필터입니다. **멀티모달** 지원 (이미지, 파일)과 함께 History 메시지 형태로 제공합니다.

## 위치
- **카테고리**: History Parts
- **출력**: history (메시지 배열)

## 역할

파이프라인의 순차 실행 흐름을 History 메시지 배열 형태로 제공합니다.

## 특징

### ✅ 멀티모달 지원
- 이미지 URL
- 파일 URL
- 텍스트
- 구조화된 JSON 데이터

### ✅ 순차 추적
- Step 1 → Step 2 → Step 3 순서 유지
- 각 단계의 프로세서 이름, 출력, 메타데이터 포함

### ✅ History 메시지 형태
```json
[
  {
    "role": "assistant",
    "content": [
      {"type": "text", "text": "[Step 1] Data_Loader: ..."},
      {"type": "image_url", "image_url": {"url": "..."}}
    ]
  }
]
```

## 설정

```python
config = {
    "context_visibility": {
        "pipeline_history_config": {
            "include_tool_nodes": True,  # Tool 노드 출력 포함
            "include_metadata": True,    # 단계 번호, 이름 포함
            "max_steps": None            # 무제한 (또는 숫자)
        }
    }
}
```

## 사용처

### ✅ 적합한 경우
- Graph Final 노드 - 멀티모달 파이프라인 종합
- 이미지 처리 파이프라인 (생성 → 분석 → 편집)
- 복잡한 워크플로우 디버깅

### ❌ 부적합한 경우
- Graph Intermediate 노드 - 히스토리 불필요
- 텍스트만 필요한 경우 - `pipeline_filter` 사용 (토큰 효율적)
- 대화형 AI - `chat_history_filter` 사용

## vs Pipeline Filter

| 특징 | Pipeline Filter | Pipeline History Filter |
|-----|----------------|------------------------|
| **위치** | system_prompt_parts | history_parts |
| **출력** | 텍스트 요약 | 메시지 배열 |
| **멀티모달** | ❌ | ✅ |
| **토큰 효율** | ✅ | ❌ (더 많은 토큰) |

## SDK 템플릿

```python
from kait_sdk.templates import create_graph_final_processor

# Pipeline History Filter 활성화
reporter = create_graph_final_processor(
    name="Image_Reporter",
    system_prompt="Analyze all images",
    include_full_history=True,
    use_multimodal_history=True  # ← pipeline_history_filter
)
```

## 출력 예시

```json
[
  {
    "role": "assistant",
    "content": [
      {"type": "text", "text": "[Step 1] Image_Generator"},
      {"type": "image_url", "image_url": {"url": "https://..."}}
    ]
  },
  {
    "role": "assistant",
    "content": [
      {"type": "text", "text": "[Step 2] Image_Analyzer"},
      {"type": "text", "text": "Analysis: bright colors, landscape"}
    ]
  }
]
```

## 참고
- [Pipeline Filter](../../system_prompt_parts/base/pipeline_filter/) - 텍스트 요약
- [Chat History Filter](../chat_history_filter/) - 대화 히스토리
