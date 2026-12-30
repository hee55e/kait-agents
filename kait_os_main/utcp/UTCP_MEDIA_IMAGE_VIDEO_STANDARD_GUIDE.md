# UTCP Image/Video 도구 제작 표준 가이드

버전: 1.0  
대상: Tool 제작 UI에서 이미지/비디오 도구를 직접 만드는 사용자 및 AI

---

## 1. 목적

이 문서는 `media/image`, `media/video` 도구를 만들 때 다음 목표를 강제합니다.

1. 도구별 하드코딩 제거
2. 첨부파일 참조 방식 단일화
3. AI가 `filename`만으로도 첨부 이미지를 능동적으로 선택 가능
4. 템플릿 복붙 후 최소 수정으로 바로 사용

코드 기준 단일 진실(SSOT):
- `kait_os_main/tools/processing/argument_processor.py`
- `kait_os_main/tools/handlers/http/http_handler_parts/core/template.py`
- `kait_os_main/tools/handlers/http/http_handler_parts/execution/request.py`

---

## 2. 바로 시작 (복붙 템플릿)

아래 템플릿 파일을 Tool 제작 UI에 그대로 붙여 넣고, `env_keys`, `url_template`, `headers`, 결과 경로만 교체하면 됩니다.

- `kait_os_main/utcp/templates/media/image_text_to_image_template.json`
- `kait_os_main/utcp/templates/media/image_edit_with_attachments_template.json`
- `kait_os_main/utcp/templates/media/video_text_to_video_template.json`
- `kait_os_main/utcp/templates/media/video_image_to_video_template.json`

---

## 3. 첨부파일 참조 표준 (중요)

### 3.1 기본 표현식

HTTP `body_template`에서 다음 표현식을 사용합니다.

- `${attachments.images[0].base64}`
- `${attachments.images[0].mime}`
- `${attachments.images[0].url}`
- `${attachments.images[0].filename}`

### 3.2 AI/사용자 인자 기반 첨부 우선 선택

다음 입력 키가 있으면 첨부 선택기(공통 로직)가 해당 파일을 우선 매칭합니다.

- `filename`
- `reference_filenames`
- `image_filenames`
- `reference_image`
- `image_ref`
- `image_reference`
- `source_image`
- `input_reference`
- `video_ref`
- `reference_video`
- `attachment_ref`
- `reference_filename`

매칭 성공 시 내부적으로 해당 첨부가 index `0`으로 재정렬되어, 기존 `${attachments.images[0]...}` 템플릿이 그대로 동작합니다.

### 3.3 매칭 규칙

1. `filename/url/id/file_id/name` 후보 필드로 비교
2. 전체 문자열 + basename 비교
3. 확장자 없는 참조(`uuid`)는 `uuid.jpg` 같은 파일명에도 매칭 허용
4. 매칭 실패 시 기존 첨부 순서 사용

---

## 4. 도구 입력 스키마 표준

이미지/비디오 도구에서 첨부 선택을 허용하려면 `inputs.properties`에 아래를 권장합니다.

```json
{
  "filename": {
    "type": "string",
    "description": "우선 참조할 첨부 파일명/URL"
  },
  "reference_filenames": {
    "type": "array",
    "items": { "type": "string" },
    "maxItems": 3,
    "description": "참조 우선순위 파일명 목록"
  }
}
```

주의:
- `additionalProperties: false`를 쓰는 도구는 위 필드를 반드시 선언해야 합니다.

---

## 5. 제작 패턴

### 5.1 Text-to-Image

- `provider_type: http`
- `body_template`: `prompt`, `model`, `size` 중심
- `metadata.output_type: image`
- 결과 경로: API 응답 구조에 맞춰 `image_path` 지정

### 5.2 Image Edit (첨부 기반)

- `attachment_based_defaults.default`에 `_multimodal_content` 구성
- 예: 이미지 파트 + 텍스트 프롬프트 파트
- `body_preprocessor.remove_empty_fields`로 빈 이미지 파트 제거

### 5.3 Text-to-Video

- 텍스트만으로 동작하도록 `input_reference` 없이 구성
- 필요하면 `async_operation`으로 폴링 정의
- `metadata.output_type: video`

### 5.3.1 Queue API (status/result 분리형)

- Queue API가 `status`와 최종 `result` 엔드포인트를 분리하면 `async_operation.result_url_template`를 함께 선언합니다.
- 상태 payload에 실패 메시지가 별도 필드로 들어오면 `async_operation.failure_path`로 명시합니다.
- 예:
  - `poll_url_template = .../requests/${operation_name}/status`
  - `result_url_template = .../requests/${operation_name}/response`
  - `completion_field = status`, `completion_value = COMPLETED`
  - `failure_path = error`

### 5.4 Image-to-Video (첨부 기반)

- `content_type: multipart/form-data`
- `body_template.input_reference = ${attachments.images[0].base64}`
- `multipart_file_fields.input_reference.decode_base64 = true`
- `mime_field = ${attachments.images[0].mime}`

### 5.5 Real-Time Image Generation (WebSocket)

- `provider_type: websocket`
- `url_template: wss://fal.run/<app>/realtime`
- `headers.Authorization = Key ${env.FAL_KEY}`
- `payload`는 HTTP `body_template`와 같은 템플릿 규칙을 사용합니다.
- 실시간 미디어는 `sync_mode: true`일 때 data URI가 `images[0].url`로 바로 반환될 수 있습니다.
- Queue 전용 필드(`priority`, `webhook_url`, `start_timeout`)는 realtime 도구에 넣지 않습니다.
- 2026-03-20 기준 fal 공식 realtime 소개 문서는 `fast-turbo-diffusion`을 여전히 예시로 들지만, 모델 페이지는 deprecated로 표시하므로 신규 도구는 현재 활성 모델만 추가합니다.

---

## 6. 필수 체크리스트

1. 카테고리가 `media/image` 또는 `media/video`인가
2. 첨부 선택 인자(`filename`, `reference_filenames`)를 스키마에 선언했는가
3. 첨부 표현식이 `${attachments.images[0]...}` 형태로 일관적인가
4. 빈 필드 제거(`body_preprocessor.remove_empty_fields`)를 설정했는가
5. `metadata.output_type` 및 결과 경로(`image_path`/`video_path`)가 맞는가
6. 비동기 API면 `async_operation`이 완전한가
7. API 키를 `${env.KEY}`로 참조하는가
8. realtime 도구라면 queue 전용 필드를 제거했는가

---

## 7. 자주 나는 문제

### 문제: 첨부가 있는데 text-to-video로 실행됨

원인:
- 첨부 표현식 누락
- `filename`은 넣었지만 실제 첨부 파일명과 불일치

조치:
- `body_template`에 `${attachments.images[0].base64}` 확인
- `filename` 값을 실제 첨부 `filename`과 동일하게 전달

### 문제: 이미지 MIME이 잘못 들어감

원인:
- multipart 파일 필드에 `mime_field` 미설정

조치:
- `multipart_file_fields.<field>.mime_field = ${attachments.images[0].mime}` 추가

### 문제: 모델은 실행됐는데 미리보기가 비어 있음

원인:
- `metadata.image_path`/`metadata.video_path` 오타

조치:
- 실제 응답 JSON 경로로 수정

---

## 8. 권장 운영 방식

1. 템플릿 복붙
2. Provider 엔드포인트/인증값 교체
3. 결과 경로 검증
4. 첨부 2개 업로드 후 `filename`으로 2번째 선택 테스트
5. 정상 확인 후 프로세서 `allowed_tools`에 연결
