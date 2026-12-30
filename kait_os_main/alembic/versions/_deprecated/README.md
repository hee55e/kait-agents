# Deprecated Migrations

이 디렉토리는 **즉시 revert된 마이그레이션**들을 표시합니다.

⚠️ **주의**: 이 마이그레이션들은 **절대 삭제하면 안 됩니다**.
- Alembic history에 이미 기록됨
- 삭제 시 데이터베이스 마이그레이션 체인이 깨짐
- 기존 데이터베이스에 downgrade 불가능

## 마이그레이션 상태

### 1. rename_streaming_column.py → revert_to_streaming_enabled.py (DEPRECATED)
- **상태**: 즉시 revert됨
- **현재 필드**: `streaming_enabled` (Boolean, default=True)
- **타임라인**:
  1. `add_user_executor_config.py`: `enable_streaming` 생성
  2. `rename_streaming_column.py`: ❌ `disable_streaming`으로 잘못 변경 (로직 반전)
  3. `revert_to_streaming_enabled.py`: ✅ `streaming_enabled`로 수정 (최종)
- **조치**: 두 파일 모두 유지 (히스토리 보존)

## 참고
새로운 마이그레이션 작성 시:
- 필드명은 긍정 로직 사용 (예: `enabled`, `active`)
- 변경 전 충분한 검토
- Revert 필요 시 새 마이그레이션으로 처리
