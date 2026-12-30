# Previous Node Output Filter

Graph 파이프라인에서 **직전 노드의 출력을 User Prompt 위치에 직접 삽입**하는 필터입니다.

## 🎯 목적

Pipeline History Filter와 달리, **전체 히스토리가 아닌 직전 노드 출력만** 제공합니다.

### Pipeline History vs Previous Node Output

| 특징 | Pipeline History Filter | Previous Node Output Filter |
|------|------------------------|----------------------------|
| **위치** | System Prompt | User Prompt |
| **범위** | 전체 히스토리 | 직전 노드만 |
| **형식** | 텍스트 요약 | 원본 데이터 |
| **멀티모달** | ❌ 텍스트만 | ✅ 이미지, 파일 지원 |
| **사용 사례** | 맥락이 필요한 대화형 | 순차 데이터 처리 체인 |

## 📋 사용 시나리오

### 1. 순차 데이터 처리 체인
```
Data Load → Parse → Analyze → Report
```
- 각 노드는 직전 노드 출력만 처리
- 전체 히스토리 불필요 (토큰 절약)

### 2. 멀티모달 파이프라인
```
Image Generation Tool → Image Analysis LLM → Image Edit LLM
```
- Tool이 이미지 URL 생성 → LLM이 이미지 직접 분석
- Previous Node Output Filter로 이미지 URL 전달

### 3. Tool → LLM → Tool 체인
```
csv_to_json → LLM Classifier → filter
```
- Tool 출력 (JSON) → LLM 처리 → 다음 Tool 입력

## ⚙️ 설정

### 프로세서 설정에서 활성화/비활성화

```python
processor = await client.processors.create(
    ProcessorUnitCreate(
        name="Middle_Node_Processor",
        processor_type="llm",
        config={
            "provider": "google",
            "model": "gemini-2.0-flash-exp",
            "system_prompt": "Process the input data...",
            "previous_node_output_filter": {
                "enabled": True,  # 필터 활성화
                "source_mode": "current_input_then_previous_output",
                "user_prompt": "입력 ${input:multimodal}"
            }
        }
    )
)
```

### source_mode

- `current_input_then_previous_output` (기본): 현재 단계 입력 우선, 없으면 previous_output 사용
- `previous_output_then_current_input`: previous_output 우선
- `current_input_only`: current_input만 사용
- `previous_output_only`: previous_output만 사용

### 템플릿 표현식

- 텍스트: `${input}`, `${previous_output.score}`, `${node_a.result}`, `${await.node_b.value}`
- 멀티모달: `${input:multimodal}`
- `user_prompt`를 비워두면 source_mode에서 선택된 원본 값이 그대로 전달됩니다.

## 🔧 작동 방식

### 1. Tool 노드 출력 처리

**Tool 출력 (JSON)**:
```json
{
  "data": [
    {"title": "News Title", "category": "business"}
  ],
  "row_count": 1
}
```

**LLM이 받는 입력**:
```
Input data:
```json
{
  "data": [
    {"title": "News Title", "category": "business"}
  ],
  "row_count": 1
}
```
```

### 2. 이미지 Tool 출력 처리

**Tool 출력**:
```json
{
  "image_url": "https://example.com/generated.png",
  "format": "png",
  "width": 1024,
  "height": 1024
}
```

**LLM이 받는 입력** (멀티모달):
```
[이미지]
format: png
width: 1024
height: 1024
```

### 3. LLM 노드 출력 처리

**LLM 출력 (텍스트)**:
```
Title: News Title, Category: business
```

**다음 LLM이 받는 입력**:
```
Title: News Title, Category: business
```

## 📊 필터 우선순위

Perception Pipeline 실행 순서:
1. System Prompt Filter → 시스템 프롬프트
2. **Previous Node Output Filter** → **User prompt 위치에 이전 노드 출력**
3. Pipeline History Filter → 시스템 프롬프트에 전체 히스토리 (선택적)

## 💡 권장 사용법

### Graph 첫 노드
```python
# 사용자 입력 받기
perception_pipeline = [
    "System Prompt Filter",
    "User Prompt Filter",           # ← 사용자 메시지
    # Previous Node Output Filter 제외
]
```

### Graph 중간 노드
```python
# 이전 노드 출력만 처리
perception_pipeline = [
    "System Prompt Filter",
    "Previous Node Output Filter",  # ← 이전 노드 출력만
    # User Prompt Filter 제외
    # Pipeline History Filter 제외 (토큰 절약)
]
```

### Graph 마지막 노드 (종합)
```python
# 전체 맥락 필요
perception_pipeline = [
    "System Prompt Filter",
    "Pipeline History Filter",      # ← 전체 히스토리
    "Previous Node Output Filter",  # ← 직전 출력 (강조용)
]
```

## 🚀 SDK 템플릿 설정

SDK에서 AI 유형별 자동 설정:

```python
# 예시: SDK에 미리 정의된 템플릿
GRAPH_NODE_TEMPLATES = {
    "entry_node": {
        "perception_pipeline": [
            "System Prompt Filter",
            "User Prompt Filter"
        ]
    },
    "intermediate_node": {
        "perception_pipeline": [
            "System Prompt Filter",
            "Previous Node Output Filter"
        ],
        "config": {
            "previous_node_output_filter": {
                "enabled": True,
                "source_mode": "current_input_then_previous_output",
                "user_prompt": "${input:multimodal}"
            }
        }
    },
    "final_node": {
        "perception_pipeline": [
            "System Prompt Filter",
            "Pipeline History Filter",
            "Previous Node Output Filter"
        ]
    }
}
```

## 🔍 디버깅

필터가 작동하는지 확인:
```python
# 로그 확인
# resolved_from=current_input | previous_output | execution_logs_fallback
```

출력이 없으면:
1. `pipeline_state.current_input` 또는 `pipeline_state.previous_output` 값이 있는지 확인
2. `source_mode` 설정이 의도와 맞는지 확인
3. 템플릿(`user_prompt`) 표현식 경로가 실제 pipeline_state와 일치하는지 확인
