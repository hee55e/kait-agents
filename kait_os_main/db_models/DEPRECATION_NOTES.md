# Deprecated Fields - Migration Guide

This document tracks deprecated database fields and provides migration paths.

## UserExecutorConfig.api_keys (DEPRECATED)

**Status:** DEPRECATED since 2025-01-14
**Replaced by:** `encrypted_secrets` + `env_variables`

### Why Deprecated?

The old `api_keys` JSON field stored API keys in plain JSON format without proper encryption.
The new system provides:
- Proper AES-256 encryption for secrets (`encrypted_secrets`)
- Separation of secret vs non-secret environment variables
- Better metadata management

### Migration Path

**DO NOT DELETE** the `api_keys` field yet - existing data may still use it.

**For new code:**
1. ✅ Use `encrypted_secrets` for API keys and sensitive data
2. ✅ Use `env_variables` for non-sensitive environment variables
3. ✅ Use `env_metadata` for additional context

**For existing data:**
- The field remains in the database for backward compatibility
- A future migration script will move all `api_keys` data to `encrypted_secrets`
- Only remove the field after verifying 100% data migration

### Code References

**Database Model:** [user_executor_config.py:53-54](../kait_os_main/db_models/user_executor_config.py#L53-L54)

```python
# API 키 설정 (암호화 필요 - DEPRECATED, use encrypted_secrets instead)
api_keys = Column(JSON, default={})  # {"openai_api_key": "...", "google_api_key": "..."}

# User Environment Variables (NEW - replaces api_keys)
encrypted_secrets = Column(Text, nullable=True)  # AES-256 암호화된 secret 값들
env_variables = Column(JSONB, default={}, nullable=False)  # 일반 환경변수 (비암호화)
```

**Schema:** [user_executor_config.py](../kait_os_main/schemas/user_executor_config.py)
- Still includes `api_keys` in Create/Update schemas for backward compatibility
- Response schemas should NOT expose `api_keys` unless explicitly required

### Migration Script (TODO)

Create: `kait_os_main/scripts/migrations/migrate_api_keys_to_encrypted_secrets.py`

```python
"""
Migrate api_keys JSON to encrypted_secrets

1. For each UserExecutorConfig with non-empty api_keys:
2. Encrypt the keys using AES-256
3. Store in encrypted_secrets field
4. Keep original api_keys as backup (don't delete yet)
5. Add metadata flag: migrated_from_api_keys = True
"""
```

### Timeline

- [ ] Phase 1 (Current): Both systems co-exist, new code uses `encrypted_secrets`
- [ ] Phase 2 (Future): Migration script moves all data
- [ ] Phase 3 (Future): Remove `api_keys` field after 100% verification
- [ ] Phase 4 (Future): Alembic migration to drop column

### Safety Checks Before Removal

```sql
-- Check for any remaining data in api_keys
SELECT COUNT(*) FROM user_executor_configs
WHERE api_keys IS NOT NULL AND api_keys != '{}';

-- Should return 0 before removing field
```

---

## Other Deprecated Fields

(None currently)
