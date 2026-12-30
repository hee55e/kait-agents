# Conversation Streaming Architecture Guide

> **이 문서의 목적**: 어떤 컴포넌트를 거쳐야 어떤 기능이 동작하는지 명확히 정의

---

## 핵심 원칙

```
세션 타입만 다르고, 나머지 스트리밍 인프라는 동일해야 한다.
```

---

## 필수 컴포넌트 체크리스트

### 1. UCF (Universal Content Format)

**파일**: `core/common/content.py`

| 기능 | UCF 필요 여부 | 설명 |
|------|--------------|------|
| 이미지 첨부 처리 | ✅ **필수** | `inline_data` 형식으로 user_input에 포함 |
| 오디오/비디오 첨부 | ✅ **필수** | 동일 |
| 텍스트만 전송 | ❌ 불필요 | 문자열 그대로 전달 가능 |

**UCF 형식 예시**:
```python
# 텍스트만
user_input = "안녕하세요"

# 이미지 포함 (UCF 리스트)
user_input = [
    {"type": "text", "text": "이 이미지를 분석해줘"},
    {"type": "inline_data", "mime_type": "image/jpeg", "data": "base64...", "filename": "photo.jpg"}
]
```

**주의**: 이미지를 `attachments`로만 보내고 `user_input`은 텍스트만 보내면 **LLM이 이미지를 인식하지 못함**.

---

### 2. Orchestrator

**파일**: `core/orchestration/pipeline_orchestrator.py`

| 기능 | Orchestrator 필요 여부 | 설명 |
|------|------------------------|------|
| 그래프 실행 | ✅ **필수** | 노드/엣지 기반 파이프라인 |
| 도구 호출 (Tool Use) | ✅ **필수** | RecursionMixin 통해 처리 |
| 컨텍스트 필터 | ✅ **필수** | ContextBuilder 호출 |
| 단순 LLM 호출 | ❌ 가능 | LLM Direct로 우회 가능 |

---

### 3. ConversationService vs Orchestrator 직접 호출

**ConversationService** (`services/conversation/conversation_service.py`):
- 히스토리 저장 (DB)
- UCF 정규화 + 이미지 추출
- 입력 타입 감지
- pipeline_end 후처리

**Orchestrator 직접 호출**:
- DB 저장 없음
- UCF 정규화 **직접 해줘야 함**
- 더 가벼움

| 세션 타입 | 권장 방식 | 이유 |
|----------|----------|------|
| Personal | ConversationService | 히스토리 DB 저장 필요 |
| World | ConversationService | 다자간 히스토리 관리 |
| Ephemeral | Orchestrator 직접 | DB 불필요, **단 UCF 직접 구성** |

---

### 4. Attachments vs UCF user_input

```
❌ 잘못된 방식 (이미지 인식 안됨):
   user_input = "이미지 분석해줘"  # 텍스트만
   attachments = [{...이미지...}]  # 별도 전달

✅ 올바른 방식:
   user_input = [
       {"type": "text", "text": "이미지 분석해줘"},
       {"type": "inline_data", ...이미지...}
   ]
   attachments = [{...이미지...}]  # 도구용 (선택)
```

**이유**: `initial_input`이 LLM의 user message가 됨. attachments는 도구에서 `${attachments.images[0]}` 형식으로 접근하는 용도.

---

## 세션별 요구사항 매트릭스

| 요구사항 | Personal | World | Ephemeral | Gallery (Ephemeral) |
|---------|----------|-------|-----------|---------------------|
| DB 저장 | ✅ | ✅ | ❌ | ❌ |
| UCF 형식 | ✅ | ✅ | ✅ | ✅ |
| ConversationService | ✅ | ✅ | ❌ | ❌ |
| Orchestrator | ✅ | ✅ | ✅ | ✅ |
| 이미지 inline 포함 | ✅ | ✅ | ✅ | ✅ |

---

## 생략 가능한 것들

### Ephemeral 세션에서 생략 가능:
- ❌ DB 히스토리 저장 (`_save_to_history`는 인메모리)
- ❌ 세션 메타데이터 업데이트
- ❌ AI-to-AI 후처리
- ❌ Memory 인덱싱

### 절대 생략 불가:
- ✅ UCF 형식 (멀티모달 시)
- ✅ Orchestrator 호출 (그래프 실행 시)
- ✅ 인메모리 히스토리 (대화 컨텍스트 유지)

---

## 흔한 실수와 해결

### 1. "이미지 첨부했는데 AI가 인식 못함"
```python
# ❌ 잘못
user_input=request.message,  # 텍스트만
attachments=normalized_attachments

# ✅ 수정
user_input=ucf_user_input,  # UCF 리스트 (이미지 포함)
attachments=normalized_attachments
```

### 2. "스트리밍이 안됨 / Initializing에서 멈춤"
- SSE 이벤트 파싱 확인
- `orchestrator.stream_turn()` yield 확인
- EventSourceResponse 헤더 확인

### 3. "도구가 첨부파일 접근 못함"
- `attachments`도 함께 전달 필요 (UCF와 별개)
- 도구는 `pipeline_state["attachments"]`에서 접근

---

## 요약

```
멀티모달 = UCF 필수
그래프 = Orchestrator 필수
DB 저장 = ConversationService 필수

Ephemeral = UCF + Orchestrator (ConversationService 생략 가능)
```
