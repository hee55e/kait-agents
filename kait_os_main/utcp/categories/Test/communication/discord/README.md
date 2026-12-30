# Discord UTCP Tools

**Version**: 1.2.0
**Created**: 2025-11-23
**Updated**: 2025-11-26
**Total Tools**: 32 (일반 26 + 관리자 6)
**Category**: communication

## 개요

Discord Bot 운영에 필요한 핵심 기능을 UTCP 프로토콜로 구현한 도구 모음입니다. 모든 도구는 HTTP Handler를 사용하며, `${env.DISCORD_TOKEN}` 환경변수를 통해 인증합니다.

## 환경 설정

### 필수 환경변수
```bash
DISCORD_TOKEN=your_bot_token_here
```

### 봇 권한 요구사항
- **기본**: Send Messages, Read Message History, Add Reactions
- **관리**: Manage Messages (메시지 삭제/고정), Manage Nicknames
- **고급**: Manage Roles (역할 관리), Manage Threads (스레드 관리)
- **관리자**: Kick Members, Ban Members, Manage Channels, Create Instant Invite

## 도구 목록

### Tier 1: 필수 (6개) - 봇 기본 동작

| 도구명 | 설명 | 주요 기능 |
|--------|------|-----------|
| `discord_send_message` | 메시지 전송 | 텍스트, 임베드, TTS 지원 |
| `discord_get_channel` | 채널 정보 조회 | 채널 메타데이터 확인 |
| `discord_get_messages` | 메시지 히스토리 조회 | 최근/특정 메시지 검색 |
| `discord_add_reaction` | 리액션 추가 | 이모지 반응 추가 |
| `discord_remove_reaction` | 리액션 제거 | 이모지 반응 제거 |
| `discord_delete_message` | 메시지 삭제 | 메시지 영구 삭제 |

### Tier 2: 유용 (6개) - 봇 관리/운영

| 도구명 | 설명 | 주요 기능 |
|--------|------|-----------|
| `discord_edit_message` | 메시지 수정 | 내용/임베드 변경 |
| `discord_pin_message` | 메시지 고정 | 중요 메시지 상단 고정 |
| `discord_unpin_message` | 메시지 고정 해제 | 고정 메시지 해제 |
| `discord_get_guild` | 서버 정보 조회 | 서버 메타데이터 확인 |
| `discord_list_channels` | 채널 목록 조회 | 전체 채널 리스트 |
| `discord_get_member` | 멤버 정보 조회 | 닉네임, 역할, 가입일 |

### Tier 3: 고급 (4개) - 특수 기능

| 도구명 | 설명 | 주요 기능 |
|--------|------|-----------|
| `discord_create_thread` | 스레드 생성 | 공개/비공개 스레드 |
| `discord_add_role` | 역할 부여 | 멤버에게 역할 추가 |
| `discord_remove_role` | 역할 제거 | 멤버에게서 역할 삭제 |
| `discord_send_dm` | DM 전송 | 개인 메시지 전송 |

### Tier 4: 역할 관리 (4개) - 역할 CRUD

| 도구명 | 설명 | 주요 기능 |
|--------|------|-----------|
| `discord_list_roles` | 역할 목록 조회 | 서버 전체 역할 ID, 색상, 순위 확인 |
| `discord_create_role` | 역할 생성 | 이름, 색상, 권한 설정 |
| `discord_edit_role` | 역할 수정 | 색상, 이름, 멘션 가능 여부 변경 |
| `discord_delete_role` | 역할 삭제 | 역할 영구 삭제 |

### Tier 5: 멤버 관리 (6개) - 멤버 관리 도구

| 도구명 | 설명 | 주요 기능 |
|--------|------|-----------|
| `discord_list_members` | 멤버 목록 조회 | 서버 멤버 ID, 닉네임, 역할 확인 |
| `discord_get_user` | 사용자 정보 조회 | Discord 계정 공개 정보 조회 |
| `discord_set_nickname` | 닉네임 변경 | 멤버 서버 닉네임 수정 |
| `discord_kick_member` | 멤버 추방 | 서버에서 멤버 추방 |
| `discord_ban_member` | 멤버 차단 | 서버에서 멤버 영구 차단 |
| `discord_unban_member` | 차단 해제 | 차단된 멤버 해제 |

### Tier 6: 채널 관리 (4개) - 채널 CRUD

| 도구명 | 설명 | 주요 기능 |
|--------|------|-----------|
| `discord_create_channel` | 채널 생성 | 텍스트/음성/카테고리 생성 |
| `discord_edit_channel` | 채널 수정 | 이름, 주제, 슬로우 모드 변경 |
| `discord_delete_channel` | 채널 삭제 | 채널 영구 삭제 |
| `discord_create_invite` | 초대 링크 생성 | 만료 시간, 사용 횟수 설정 |

### Tier 7: 유틸리티 (3개) - 편의 도구

| 도구명 | 설명 | 주요 기능 |
|--------|------|-----------|
| `discord_reply_message` | 메시지 답장 | 특정 메시지에 답장 |
| `discord_list_bans` | 차단 목록 조회 | 차단된 사용자 목록 확인 |
| `discord_typing_indicator` | 입력 중 표시 | 봇이 입력 중임을 표시 |

### Tier 8: 음성 채널 (4개) - 음성 관련

| 도구명 | 설명 | 주요 기능 |
|--------|------|-----------|
| `discord_get_voice_state` | 음성 상태 조회 | 사용자 음성 채널 위치, 음소거 상태 |
| `discord_move_member_voice` | 음성 이동 | 멤버를 다른 음성 채널로 이동 |
| `discord_mute_member` | 음소거/청각차단 | 서버 음소거, 서버 청각차단 |
| `discord_timeout_member` | 타임아웃 | 일시적 채팅 금지 (최대 28일) |

### 🔒 Admin 폴더 (6개) - 위험한 권한

**⚠️ `/admin/` 폴더에 별도 보관 (되돌릴 수 없는 작업)**

| 도구명 | 위험도 | 설명 |
|--------|--------|------|
| `discord_kick_member` | 🟡 | 멤버 추방 |
| `discord_ban_member` | 🔴 | 멤버 영구 차단 |
| `discord_unban_member` | 🟢 | 차단 해제 |
| `discord_delete_channel` | 🔴 | 채널 영구 삭제 |
| `discord_delete_role` | 🟡 | 역할 삭제 |
| `discord_bulk_delete_messages` | 🟡 | 대량 메시지 삭제 |

## 사용 예시

### 1. 투표 만들기 (AI 자동 체인 호출)

```
User: "점심 메뉴 투표 만들어줘"

AI 실행:
1. discord_send_message({
     channel_id: "123...",
     embeds: [{
       title: "🍽️ 점심 메뉴 투표",
       description: "1️⃣ 짜장면\n2️⃣ 짬뽕\n3️⃣ 탕수육"
     }]
   })
   → message_id: "987..."

2. discord_add_reaction({channel_id: "123...", message_id: "987...", emoji: "1️⃣"})
3. discord_add_reaction({channel_id: "123...", message_id: "987...", emoji: "2️⃣"})
4. discord_add_reaction({channel_id: "123...", message_id: "987...", emoji: "3️⃣"})
```

### 2. 공지사항 고정

```
1. discord_send_message({
     channel_id: "123...",
     content: "📢 중요 공지: 서버 점검 예정"
   })
   → message_id: "456..."

2. discord_pin_message({
     channel_id: "123...",
     message_id: "456..."
   })
```

### 3. 역할 자동 부여

```
discord_add_role({
  guild_id: "111...",
  user_id: "222...",
  role_id: "333..."
})
```

### 4. 새 역할 생성 및 색상 변경

```
1. discord_create_role({
     guild_id: "111...",
     name: "VIP",
     color: 16711680,  // 빨강
     hoist: true,
     mentionable: true
   })
   → role_id: "444..."

2. discord_edit_role({
     guild_id: "111...",
     role_id: "444...",
     color: 255  // 파랑으로 변경
   })
```

### 5. 멤버 닉네임 변경

```
discord_set_nickname({
  guild_id: "111...",
  user_id: "222...",
  nick: "새로운닉네임"
})
```

### 6. 채널 생성 및 초대 링크

```
1. discord_create_channel({
     guild_id: "111...",
     name: "공지사항",
     type: 0,
     topic: "중요 공지가 올라오는 채널입니다"
   })
   → channel_id: "555..."

2. discord_create_invite({
     channel_id: "555...",
     max_age: 0,      // 무제한
     max_uses: 100    // 100번 사용 가능
   })
   → code: "AbCdEf"
```

## 아키텍처 특징

### ✅ 장점
- **제로 코드 수정**: JSON만으로 도구 추가
- **환경변수 통합**: `${env.DISCORD_TOKEN}` 자동 치환
- **HTTP Handler**: 표준 REST API 호출
- **LLM 친화적**: 명확한 description과 JSON Schema
- **재사용 가능**: 작은 단위 도구 조합

### ⚠️ 제약사항
- **DM 전송**: 2단계 API 호출 필요 (채널 생성 → 메시지 전송)
  - 현재는 채널 생성만 구현
  - AI가 순차적으로 호출하거나 Native Handler로 체이닝 필요
- **웹훅**: 별도 구현 필요
- **파일 업로드**: multipart/form-data 처리 필요 (HTTP Handler 확장 필요)

## 디렉토리 구조

```
kait_os_main/utcp/categories/communication/discord/
├── README.md                    # 이 문서
├── PERMISSIONS_GUIDE.md         # 권한 상세 가이드
│
├── messages/                    # 메시지 관련 (8개)
│   ├── discord_send_message.json
│   ├── discord_get_messages.json
│   ├── discord_delete_message.json
│   ├── discord_edit_message.json
│   ├── discord_pin_message.json
│   ├── discord_unpin_message.json
│   ├── discord_reply_message.json
│   └── discord_typing_indicator.json
│
├── channels/                    # 채널 관련 (6개)
│   ├── discord_get_channel.json
│   ├── discord_list_channels.json
│   ├── discord_create_channel.json
│   ├── discord_edit_channel.json
│   ├── discord_create_thread.json
│   └── discord_create_invite.json
│
├── roles/                       # 역할 관련 (5개)
│   ├── discord_list_roles.json
│   ├── discord_create_role.json
│   ├── discord_edit_role.json
│   ├── discord_add_role.json
│   └── discord_remove_role.json
│
├── members/                     # 멤버 관련 (5개)
│   ├── discord_list_members.json
│   ├── discord_get_member.json
│   ├── discord_get_user.json
│   ├── discord_set_nickname.json
│   └── discord_timeout_member.json
│
├── voice/                       # 음성 채널 (3개)
│   ├── discord_get_voice_state.json
│   ├── discord_move_member_voice.json
│   └── discord_mute_member.json
│
├── reactions/                   # 리액션 (2개)
│   ├── discord_add_reaction.json
│   └── discord_remove_reaction.json
│
├── server/                      # 서버 레벨 (3개)
│   ├── discord_get_guild.json
│   ├── discord_list_bans.json
│   └── discord_send_dm.json
│
└── admin/                       # 🔒 위험한 도구 (6개)
    ├── README.md
    ├── discord_kick_member.json
    ├── discord_ban_member.json
    ├── discord_unban_member.json
    ├── discord_delete_channel.json
    ├── discord_delete_role.json
    └── discord_bulk_delete_messages.json
```

**총 38개 도구** (일반 32 + admin 6)

## 향후 확장 가능

### 추가 가능한 도구들 (HTTP Handler)
- `discord_create_webhook` - 웹훅 생성
- `discord_send_webhook_message` - 웹훅으로 메시지 전송
- `discord_upload_file` - 파일 업로드 (multipart 지원 필요)
- `discord_get_reactions` - 리액션 사용자 목록 조회
- `discord_search_members` - 멤버 검색

### 음악 재생 기능 (HTTP로 불가능 ❌)
Discord 음악 봇은 **WebSocket + UDP 스트리밍**이 필요합니다.
→ SDK(`discord_bot.py`)에서 `discord.py[voice]` + FFmpeg로 구현 필요
→ 또는 Lavalink 서버 연동

### MCP 스타일 생태계 배포
나중에 KAIT 마켓 시스템 구축 시:
```json
{
  "package_name": "discord-bot-essentials",
  "version": "1.1.0",
  "tools": 28,
  "category": "communication",
  "author": "KAIT Team",
  "install": "auto"
}
```

## 테스트 체크리스트

- [ ] `DISCORD_TOKEN` 환경변수 설정 확인
- [ ] 백엔드 재시작 후 도구 로드 확인
- [ ] `discord_send_message` 기본 동작 테스트
- [ ] `discord_add_reaction` 투표 시나리오 테스트
- [ ] 채널 ID, 서버 ID 추출 방법 문서화
- [ ] Discord Bot 권한 설정 가이드 작성

## 참고 자료

- **Discord API v10**: https://discord.com/developers/docs/intro
- **UTCP 스펙**: `docs/UTCP_COMPLETE_SPECIFICATION.md`
- **환경변수 설정**: `core/execution/utils.py` (동적 env 처리)
