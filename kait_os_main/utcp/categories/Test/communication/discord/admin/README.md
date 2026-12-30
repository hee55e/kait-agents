# Discord Admin Tools (위험한 권한)

**⚠️ 주의**: 이 폴더의 도구들은 **되돌릴 수 없는 작업**을 수행합니다.

## 포함된 도구

| 도구 | 위험도 | 설명 |
|------|--------|------|
| `discord_kick_member` | 🟡 중간 | 멤버 추방 (재입장 가능) |
| `discord_ban_member` | 🔴 높음 | 멤버 영구 차단 + 메시지 삭제 옵션 |
| `discord_unban_member` | 🟢 낮음 | 차단 해제 |
| `discord_delete_channel` | 🔴 높음 | 채널 영구 삭제 (모든 메시지 포함) |
| `discord_delete_role` | 🟡 중간 | 역할 삭제 (멤버 역할 해제됨) |
| `discord_bulk_delete_messages` | 🟡 중간 | 대량 메시지 삭제 (2주 이내) |

## 필요 권한

- `Kick Members` - 멤버 추방
- `Ban Members` - 멤버 차단/해제
- `Manage Channels` - 채널 삭제
- `Manage Roles` - 역할 삭제
- `Manage Messages` - 메시지 삭제

## 사용 권장사항

1. **확인 절차**: AI가 이 도구를 사용하기 전 사용자 확인을 요청하도록 설정
2. **로깅**: 모든 사용 내역을 로깅
3. **권한 분리**: 필요한 경우에만 이 폴더의 도구를 AI에게 제공
