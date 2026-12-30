# KAIT SDK - Universal Content Format (UCF) Guide

UCF는 텍스트와 멀티모달 데이터(이미지, 오디오, 비디오 등)를 하나의 통합된 형식으로 표현하는 KAIT의 표준 포맷입니다. OpenAI, Anthropic 등 최신 LLM API의 content 구조와 호환됩니다.

## 📋 목차

- [기본 개념](#기본-개념)
- [타입 정의](#타입-정의)
- [헬퍼 함수](#헬퍼-함수)
- [사용 예제](#사용-예제)
- [유틸리티 함수](#유틸리티-함수)
- [마이그레이션 가이드](#마이그레이션-가이드)

## 기본 개념

### UCF란?

UCF는 `Union[str, List[ContentPart]]` 타입입니다:

- **순수 텍스트**: 문자열로 표현 (하위 호환성)
- **멀티모달 콘텐츠**: content parts 리스트로 표현

```python
# 순수 텍스트
message = "Hello, world!"

# 멀티모달
message = [
    {"type": "text", "text": "What's in this image?"},
    {"type": "image_url", "image_url": "https://example.com/image.jpg"}
]
```

### 왜 UCF가 필요한가?

1. **멀티모달 지원**: 텍스트, 이미지, 오디오, 비디오를 하나의 메시지에 포함
2. **LLM API 호환성**: OpenAI, Anthropic 등의 표준을 따름
3. **타입 안전성**: TypedDict로 명확한 구조 정의
4. **하위 호환성**: 기존 문자열 방식도 그대로 작동

## 타입 정의

### UniversalContent

```python
from kait_sdk.models import UniversalContent

# 두 가지 형태 모두 가능
message: UniversalContent = "Hello"
message: UniversalContent = [{"type": "text", "text": "Hello"}]
```

### ContentPart 타입들

#### TextContentPart

텍스트 콘텐츠 파트:

```python
from kait_sdk.models import TextContentPart

text_part: TextContentPart = {
    "type": "text",
    "text": "Hello, world!"
}
```

#### ImageURLContentPart

이미지 URL 콘텐츠 파트:

```python
from kait_sdk.models import ImageURLContentPart

# 단순 URL
image_part: ImageURLContentPart = {
    "type": "image_url",
    "image_url": "https://example.com/image.jpg"
}

# 디테일 수준 지정
image_part: ImageURLContentPart = {
    "type": "image_url",
    "image_url": {
        "url": "https://example.com/image.jpg",
        "detail": "high"  # "auto", "low", "high"
    }
}
```

#### ImageBase64ContentPart

Base64 인코딩된 이미지:

```python
from kait_sdk.models import ImageBase64ContentPart

image_part: ImageBase64ContentPart = {
    "type": "image",
    "source": {
        "type": "base64",
        "media_type": "image/jpeg",
        "data": "iVBORw0KGgo..."
    }
}
```

#### AudioContentPart

오디오 콘텐츠:

```python
from kait_sdk.models import AudioContentPart

audio_part: AudioContentPart = {
    "type": "audio",
    "audio": {
        "url": "https://example.com/audio.mp3",
        "duration": 10.5
    }
}
```

#### VideoContentPart

비디오 콘텐츠:

```python
from kait_sdk.models import VideoContentPart

video_part: VideoContentPart = {
    "type": "video",
    "video": {
        "url": "https://example.com/video.mp4",
        "duration": 30.0
    }
}
```

#### ToolUseContentPart / ToolResultContentPart

도구 사용 및 결과 (Anthropic Claude 스타일):

```python
from kait_sdk.models import ToolUseContentPart, ToolResultContentPart

# 도구 사용
tool_use: ToolUseContentPart = {
    "type": "tool_use",
    "id": "toolu_123",
    "name": "get_weather",
    "input": {"location": "Seoul"}
}

# 도구 결과
tool_result: ToolResultContentPart = {
    "type": "tool_result",
    "tool_use_id": "toolu_123",
    "content": "The weather in Seoul is sunny, 25°C"
}
```

## 헬퍼 함수

수동으로 딕셔너리를 작성하는 대신 헬퍼 함수를 사용하세요:

### text_part()

```python
from kait_sdk.models import text_part

part = text_part("Hello, world!")
# 결과: {"type": "text", "text": "Hello, world!"}
```

### image_url_part()

```python
from kait_sdk.models import image_url_part

# 단순 URL
part = image_url_part("https://example.com/image.jpg")
# 결과: {"type": "image_url", "image_url": "https://example.com/image.jpg"}

# 디테일 수준 지정
part = image_url_part("https://example.com/image.jpg", detail="high")
# 결과: {"type": "image_url", "image_url": {"url": "...", "detail": "high"}}
```

### image_base64_part()

```python
from kait_sdk.models import image_base64_part

part = image_base64_part("iVBORw0KGgo...", media_type="image/png")
# 결과: {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "..."}}
```

### audio_part()

```python
from kait_sdk.models import audio_part

part = audio_part("https://example.com/audio.mp3", duration=10.5)
# 결과: {"type": "audio", "audio": {"url": "...", "duration": 10.5}}
```

### video_part()

```python
from kait_sdk.models import video_part

part = video_part("https://example.com/video.mp4", duration=30.0)
# 결과: {"type": "video", "video": {"url": "...", "duration": 30.0}}
```

## 사용 예제

### 기본 텍스트 메시지

```python
from kait_sdk import KAITClient
from kait_sdk.models import ConversationTurnRequest

client = KAITClient(token="your_jwt_token")

# 기존 방식 (여전히 작동)
response = await client.conversation.chat(
    ai_instance_id=ai_id,
    session_id=session_id,
    message="Hello, AI!"
)
```

### 이미지 포함 메시지

```python
from kait_sdk.models import text_part, image_url_part

response = await client.conversation.chat(
    ai_instance_id=ai_id,
    session_id=session_id,
    message=[
        text_part("What's in this image?"),
        image_url_part("https://example.com/photo.jpg")
    ]
)
```

### 여러 이미지 분석

```python
from kait_sdk.models import text_part, image_url_part

response = await client.conversation.chat(
    ai_instance_id=ai_id,
    session_id=session_id,
    message=[
        text_part("Compare these two images:"),
        image_url_part("https://example.com/image1.jpg"),
        image_url_part("https://example.com/image2.jpg"),
        text_part("What are the differences?")
    ]
)
```

### Base64 이미지 전송

```python
import base64
from kait_sdk.models import text_part, image_base64_part

# 이미지 파일 읽기
with open("screenshot.png", "rb") as f:
    image_data = base64.b64encode(f.read()).decode("utf-8")

response = await client.conversation.chat(
    ai_instance_id=ai_id,
    session_id=session_id,
    message=[
        text_part("Analyze this screenshot:"),
        image_base64_part(image_data, media_type="image/png")
    ]
)
```

### 오디오 첨부

```python
from kait_sdk.models import text_part, audio_part

response = await client.conversation.chat(
    ai_instance_id=ai_id,
    session_id=session_id,
    message=[
        text_part("Transcribe this audio:"),
        audio_part("https://example.com/recording.mp3")
    ]
)
```

### 비디오 분석

```python
from kait_sdk.models import text_part, video_part

response = await client.conversation.chat(
    ai_instance_id=ai_id,
    session_id=session_id,
    message=[
        text_part("Describe what happens in this video:"),
        video_part("https://example.com/video.mp4", duration=30.0)
    ]
)
```

### 스트리밍과 함께 사용

```python
from kait_sdk.models import text_part, image_url_part

async for event in client.conversation.stream(
    ai_instance_id=ai_id,
    session_id=session_id,
    message=[
        text_part("What's happening in this image?"),
        image_url_part("https://example.com/scene.jpg")
    ]
):
    if event.event == "intermediate_token":
        print(event.data["content"], end="", flush=True)
```

## 유틸리티 함수

### extract_text()

UCF에서 텍스트만 추출:

```python
from kait_sdk.models import extract_text, text_part, image_url_part

# 순수 텍스트
text = extract_text("Hello")
# 결과: "Hello"

# 멀티모달
content = [
    text_part("Hello"),
    image_url_part("https://example.com/image.jpg"),
    text_part("World")
]
text = extract_text(content)
# 결과: "Hello World"
```

### to_content_parts()

UCF를 명시적인 content parts 리스트로 변환:

```python
from kait_sdk.models import to_content_parts

# 문자열 → content parts
parts = to_content_parts("Hello")
# 결과: [{"type": "text", "text": "Hello"}]

# 이미 content parts인 경우 그대로 반환
parts = to_content_parts([{"type": "text", "text": "Hello"}])
# 결과: [{"type": "text", "text": "Hello"}]
```

### is_multimodal()

UCF가 멀티모달 콘텐츠를 포함하는지 확인:

```python
from kait_sdk.models import is_multimodal, text_part, image_url_part

# 순수 텍스트
is_multimodal("Hello")  # False

# 텍스트만 포함
is_multimodal([text_part("Hello")])  # False

# 이미지 포함
is_multimodal([
    text_part("Hello"),
    image_url_part("https://example.com/image.jpg")
])  # True
```

## 마이그레이션 가이드

### 기존 코드 (문자열만 사용)

```python
# Before
response = await client.conversation.chat(
    ai_instance_id=ai_id,
    session_id=session_id,
    message="Hello, AI!"
)
```

**변경 필요 없음!** 기존 코드는 그대로 작동합니다.

### 멀티모달로 업그레이드

```python
# After
from kait_sdk.models import text_part, image_url_part

response = await client.conversation.chat(
    ai_instance_id=ai_id,
    session_id=session_id,
    message=[
        text_part("Hello, AI! What's in this image?"),
        image_url_part("https://example.com/photo.jpg")
    ]
)
```

### Discord 봇 예제

```python
import discord
from kait_sdk import KAITClient
from kait_sdk.models import text_part, image_url_part

client = KAITClient(token="your_jwt_token")

@bot.event
async def on_message(message):
    if message.author == bot.user:
        return

    # 사용자 메시지 구성
    content_parts = [text_part(message.content)]

    # 첨부 이미지 추가
    for attachment in message.attachments:
        if attachment.content_type and attachment.content_type.startswith("image/"):
            content_parts.append(image_url_part(attachment.url))

    # KAIT에 전송
    async for event in client.conversation.stream(
        ai_instance_id=ai_id,
        session_id=session_id,
        message=content_parts
    ):
        # 이벤트 처리...
        pass
```

### 웹 UI 파일 업로드

```python
from fastapi import FastAPI, UploadFile
from kait_sdk.models import text_part, image_base64_part
import base64

@app.post("/chat")
async def chat(message: str, file: UploadFile = None):
    content_parts = [text_part(message)]

    if file:
        # 파일 읽기
        file_data = await file.read()
        base64_data = base64.b64encode(file_data).decode("utf-8")

        # UCF에 추가
        content_parts.append(
            image_base64_part(base64_data, media_type=file.content_type)
        )

    response = await client.conversation.chat(
        ai_instance_id=ai_id,
        session_id=session_id,
        message=content_parts
    )

    return {"response": response.ai_message}
```

## 프론트엔드와의 호환성

### 백엔드 UCF 구조

백엔드는 이미 UCF를 지원합니다. SDK의 UCF는 백엔드 표준과 완벽히 호환됩니다:

```python
# 백엔드 UCF 타입 (kait_os_main/core/ucf.py)
UniversalContent = Union[str, List[ContentPart]]

# SDK UCF 타입 (kait_sdk/models/ucf.py)
UniversalContent = Union[str, List[ContentPart]]
```

둘 다 동일한 구조를 사용하므로, SDK로 작성한 메시지는 백엔드에서 그대로 처리됩니다.

### 프론트엔드 예제

프론트엔드에서도 동일한 UCF 구조를 사용합니다:

```javascript
// JavaScript/TypeScript
const message = [
    {type: "text", text: "What's in this image?"},
    {type: "image_url", image_url: "https://example.com/image.jpg"}
];

fetch("/api/conversation/send", {
    method: "POST",
    body: JSON.stringify({
        ai_instance_id: aiId,
        session_id: sessionId,
        user_message: message
    })
});
```

## 추가 정보

- UCF 타입 정의: `kait_sdk/models/ucf.py`
- 백엔드 UCF 구현: `kait_os_main/core/ucf.py`
- 이벤트 가이드: `kait_sdk/EVENTS_GUIDE.md`
- 예제 코드: `kait_sdk/examples/`

## TypeScript 타입 정의

TypeScript를 사용하는 경우:

```typescript
type TextContentPart = {
    type: "text";
    text: string;
};

type ImageURLContentPart = {
    type: "image_url";
    image_url: string | {url: string; detail?: "auto" | "low" | "high"};
};

type ImageBase64ContentPart = {
    type: "image";
    source: {
        type: "base64";
        media_type: string;
        data: string;
    };
};

type AudioContentPart = {
    type: "audio";
    audio: {url: string; duration?: number};
};

type VideoContentPart = {
    type: "video";
    video: {url: string; duration?: number};
};

type ContentPart =
    | TextContentPart
    | ImageURLContentPart
    | ImageBase64ContentPart
    | AudioContentPart
    | VideoContentPart;

type UniversalContent = string | ContentPart[];
```

## 베스트 프랙티스

1. **헬퍼 함수 사용**: 수동 딕셔너리 작성보다 `text_part()`, `image_url_part()` 등 사용
2. **타입 힌트 활용**: IDE 자동완성을 위해 타입 힌트 명시
3. **순수 텍스트는 문자열로**: 멀티모달이 아니면 굳이 리스트로 만들 필요 없음
4. **이미지 크기 주의**: Base64는 큰 이미지의 경우 URL 방식 권장
5. **에러 처리**: 잘못된 URL이나 형식에 대한 에러 핸들링 추가

```python
from kait_sdk.models import text_part, image_url_part, is_multimodal

# ✅ Good
message = [
    text_part("Analyze this:"),
    image_url_part("https://example.com/image.jpg")
]

# ❌ Bad (수동 딕셔너리)
message = [
    {"type": "text", "text": "Analyze this:"},
    {"type": "image_url", "image_url": "https://example.com/image.jpg"}
]

# ✅ Good (순수 텍스트는 문자열로)
message = "Hello, world!"

# ❌ Bad (불필요한 복잡성)
message = [{"type": "text", "text": "Hello, world!"}]
```
