# Discord 봇 권한 가이드

## 권한 카테고리별 설명

### 일반 권한 (General Permissions)

| 권한 | 설명 | 필요한 도구 |
|------|------|-------------|
| **View Channels** | 채널 보기 | 모든 도구의 기본 |
| **Manage Channels** | 채널 생성/삭제/수정 | `discord_create_channel`, `discord_edit_channel`, `discord_delete_channel` |
| **Manage Roles** | 역할 생성/삭제/수정/부여 | `discord_*_role` 전체 |
| **Create Instant Invite** | 초대 링크 생성 | `discord_create_invite` |
| **Manage Nicknames** | 다른 멤버 닉네임 변경 | `discord_set_nickname` |
| **Kick Members** | 멤버 추방 | `discord_kick_member` |
| **Ban Members** | 멤버 차단 | `discord_ban_member`, `discord_unban_member` |
| **Moderate Members** | 타임아웃 부여 | `discord_timeout_member` |

### 텍스트 권한 (Text Permissions)

| 권한 | 설명 | 필요한 도구 |
|------|------|-------------|
| **Send Messages** | 메시지 전송 | `discord_send_message`, `discord_reply_message` |
| **Send TTS Messages** | TTS 메시지 전송 | `discord_send_message` (tts: true) |
| **Manage Messages** | 메시지 삭제/고정 | `discord_delete_message`, `discord_pin_message`, `discord_bulk_delete_messages` |
| **Embed Links** | 링크 미리보기 표시 | embeds 사용 시 |
| **Attach Files** | 파일 첨부 | (미구현) |
| **Read Message History** | 메시지 기록 읽기 | `discord_get_messages` |
| **Mention @everyone** | @everyone, @here 멘션 | `discord_send_message` |
| **Add Reactions** | 리액션 추가 | `discord_add_reaction` |
| **Use Application Commands** | 슬래시 명령어 사용 | 봇의 `/command` 실행 권한 |
| **Create Public Threads** | 공개 스레드 생성 | `discord_create_thread` |
| **Create Private Threads** | 비공개 스레드 생성 | `discord_create_thread` |

### 음성 권한 (Voice Permissions)

| 권한 | 설명 | 필요한 도구/기능 |
|------|------|------------------|
| **Connect** | 음성 채널 접속 | 음악 재생 시 필요 |
| **Speak** | 음성 채널에서 말하기 | 음악 재생 시 필요 |
| **Video** | 웹캠/화면공유 | 화상회의 기능 시 |
| **Mute Members** | 서버 음소거 | `discord_mute_member` |
| **Deafen Members** | 서버 청각 차단 | `discord_mute_member` |
| **Move Members** | 음성 채널 이동 | `discord_move_member_voice` |

---

## 멘션 형식

Discord에서 멘션하려면 특별한 형식을 사용합니다:

| 대상 | 형식 | 예시 |
|------|------|------|
| 사용자 | `<@user_id>` | `<@123456789>` |
| 역할 | `<@&role_id>` | `<@&987654321>` |
| 채널 | `<#channel_id>` | `<#111222333>` |
| 전체 | `@everyone` | `@everyone` |
| 온라인 | `@here` | `@here` |

**예시:**
```json
{
  "channel_id": "123...",
  "content": "<@987654321> 님, <#111222333> 채널을 확인해주세요!"
}
```

---

## 음악 재생 기능

### ❌ UTCP(HTTP API)만으로는 불가능

Discord 음악 봇이 작동하는 방식:
1. **음성 채널 연결** (WebSocket Gateway)
2. **오디오 스트림 전송** (UDP + Opus 인코딩)
3. **YouTube/Spotify 등에서 음원 추출** (youtube-dl, yt-dlp)
4. **실시간 스트리밍** (FFmpeg)

이 모든 과정은 **실시간 연결**이 필요하며, HTTP API 호출로는 불가능합니다.

### ✅ 가능한 대안

#### 1. SDK 레벨에서 구현 (discord_bot.py 확장)

```python
# discord.py의 VoiceClient 사용
@bot.command()
async def play(ctx, url: str):
    voice_channel = ctx.author.voice.channel
    voice_client = await voice_channel.connect()

    # FFmpeg + yt-dlp로 오디오 스트리밍
    source = discord.FFmpegPCMAudio(url)
    voice_client.play(source)
```

**필요한 것:**
- `discord.py[voice]` 패키지
- FFmpeg 설치
- `yt-dlp` 또는 `youtube-dl`

#### 2. Lavalink 서버 연동

Lavalink는 Discord 음악 재생을 위한 별도 서버입니다.
- UTCP 도구로 Lavalink API 호출 가능
- 별도 Lavalink 서버 운영 필요

#### 3. 외부 음악 봇 제어

기존 음악 봇(Rythm, Groovy 등)의 명령어를 메시지로 전송:
```json
{
  "channel_id": "123...",
  "content": "!play https://youtube.com/..."
}
```

---

## 권장 권한 조합

### 기본 봇 (메시지만)
```
- View Channels
- Send Messages
- Read Message History
- Add Reactions
- Embed Links
```

### 관리 봇 (역할/멤버 관리)
```
기본 +
- Manage Roles
- Manage Nicknames
- Kick Members
- Moderate Members
```

### 고급 봇 (전체 관리)
```
관리 +
- Ban Members
- Manage Channels
- Manage Messages
```

### 음악 봇
```
기본 +
- Connect
- Speak
- Move Members (선택)
```

---

## TTS (Text-to-Speech)

`discord_send_message`에서 `tts: true` 옵션 사용:

```json
{
  "channel_id": "123...",
  "content": "이 메시지가 음성으로 읽힙니다",
  "tts": true
}
```

**주의:**
- 채널에 접속한 모든 사용자에게 TTS가 재생됨
- `Send TTS Messages` 권한 필요
- 남용 시 사용자들에게 불편할 수 있음
