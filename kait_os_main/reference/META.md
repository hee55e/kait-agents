## Intent
`kait_os_main/reference`는 폐기하지 않고 보존할 가치가 있는 실험/이전 구현을 저장해, 미래 기능 설계 시 비교 근거를 제공하기 위한 레이어.

## Linkage
- 데이터 소스 의존: `crud_cognitive_architecture`, `ChatSessionModel`, `ChatMessageModel`, `NeuralImprintModel`, `SessionImageModel`.
- 인증 연계: `get_current_active_user`.
- 전송 포맷: `fastapi.responses.StreamingResponse`.

## Constraints
- reference 코드는 "현재 운영 경로"로 가정하지 않음.
- 보안 민감 정보는 `_strip_secrets()` 규칙을 벗어나지 않음.
- 활성화 전 테스트/권한/성능 검증 없이 운영 경로 편입 금지.
