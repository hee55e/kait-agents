# WebSocket Architecture for Real-time World Sessions

## 📊 현재 문제점

1. **폴링 기반 업데이트**: 2초마다 히스토리 요청
2. **AI-to-AI 스트리밍 블랙홀**: 다른 참여자가 볼 수 없음
3. **단방향 스트리밍**: 오직 요청자만 스트림 수신
4. **확장성 문제**: 사용자 증가시 폴링 부하 급증

## 🎯 설계 목표

### 핵심 원칙
1. **실시간성**: 모든 이벤트 즉시 전파
2. **확장성**: 수백만 사용자 지원
3. **격리성**: 세션간 완벽한 분리
4. **신뢰성**: 연결 끊김시 자동 재연결

## 🏗️ 아키텍처 설계

### 1. 계층 구조

```
┌─────────────────────────────────────────────────┐
│                   Client Layer                   │
│         (React WebSocket Hook + Store)           │
└──────────────────┬──────────────────────────────┘
                   │ WSS
┌──────────────────▼──────────────────────────────┐
│              WebSocket Gateway                   │
│         (FastAPI WebSocket Endpoint)             │
└──────────────────┬──────────────────────────────┘
                   │
┌──────────────────▼──────────────────────────────┐
│           Session Manager Service                │
│     (Connection Pool + Subscription Map)         │
└──────────────────┬──────────────────────────────┘
                   │
┌──────────────────▼──────────────────────────────┐
│             Event Bus (Redis)                    │
│         (Pub/Sub for Scalability)               │
└──────────────────────────────────────────────────┘
```

### 2. 디렉토리 구조

```
services/
├── realtime/
│   ├── __init__.py
│   ├── websocket_gateway.py        # WebSocket 엔드포인트
│   ├── session_manager.py          # 세션별 연결 관리
│   ├── connection_pool.py          # 연결 풀 관리
│   ├── event_bus.py               # Redis Pub/Sub
│   └── message_types.py           # 메시지 타입 정의
│
├── streaming/
│   ├── __init__.py
│   ├── broadcast_manager.py       # 브로드캐스트 로직
│   └── stream_aggregator.py       # 스트림 집계
│
└── world_session/
    ├── __init__.py
    └── realtime_handler.py        # 월드 세션 실시간 처리
```

## 🔌 WebSocket Protocol

### 메시지 타입

```typescript
// Client → Server
interface ClientMessage {
  type: 'subscribe' | 'unsubscribe' | 'heartbeat';
  sessionId?: string;
  data?: any;
}

// Server → Client
interface ServerMessage {
  type: 'event' | 'error' | 'connected' | 'subscribed';
  event?: EventType;
  data?: any;
  timestamp: number;
}

enum EventType {
  // 메시지 이벤트
  MESSAGE_ADDED = 'message.added',
  MESSAGE_UPDATED = 'message.updated',
  MESSAGE_DELETED = 'message.deleted',

  // 스트리밍 이벤트
  STREAM_START = 'stream.start',
  STREAM_TOKEN = 'stream.token',
  STREAM_END = 'stream.end',

  // AI 이벤트
  AI_THINKING = 'ai.thinking',
  AI_RESPONDING = 'ai.responding',
  AI_COMPLETED = 'ai.completed',

  // 참여자 이벤트
  PARTICIPANT_JOINED = 'participant.joined',
  PARTICIPANT_LEFT = 'participant.left',
  PARTICIPANT_TYPING = 'participant.typing',

  // 요청 이벤트
  REQUEST_STARTED = 'request.started',
  REQUEST_CANCELLED = 'request.cancelled',
  REQUEST_FAILED = 'request.failed'
}
```

## 💻 구현 상세

### 1. WebSocket Gateway

```python
# services/realtime/websocket_gateway.py
from fastapi import WebSocket, WebSocketDisconnect
from typing import Dict, Set
import asyncio
import json

class WebSocketGateway:
    def __init__(self):
        self.session_manager = SessionManager()
        self.event_bus = EventBus()

    async def handle_connection(
        self,
        websocket: WebSocket,
        user_id: str
    ):
        await websocket.accept()
        connection_id = str(uuid4())

        try:
            # 연결 등록
            await self.session_manager.register_connection(
                connection_id,
                websocket,
                user_id
            )

            # 메시지 처리 루프
            await self._message_loop(websocket, connection_id, user_id)

        except WebSocketDisconnect:
            await self.session_manager.unregister_connection(connection_id)
        except Exception as e:
            logger.error(f"WebSocket error: {e}")
            await websocket.close()

    async def _message_loop(
        self,
        websocket: WebSocket,
        connection_id: str,
        user_id: str
    ):
        # 동시에 수신과 송신 처리
        receive_task = asyncio.create_task(
            self._receive_messages(websocket, connection_id, user_id)
        )
        send_task = asyncio.create_task(
            self._send_messages(websocket, connection_id)
        )

        done, pending = await asyncio.wait(
            [receive_task, send_task],
            return_when=asyncio.FIRST_COMPLETED
        )

        # 하나가 끝나면 다른 것도 취소
        for task in pending:
            task.cancel()
```

### 2. Session Manager

```python
# services/realtime/session_manager.py
class SessionManager:
    def __init__(self):
        # connection_id -> WebSocket
        self.connections: Dict[str, WebSocket] = {}

        # session_id -> Set[connection_id]
        self.session_subscriptions: Dict[str, Set[str]] = {}

        # connection_id -> user_id
        self.connection_users: Dict[str, str] = {}

        # user_id -> Set[connection_id]
        self.user_connections: Dict[str, Set[str]] = {}

    async def subscribe_to_session(
        self,
        connection_id: str,
        session_id: str
    ):
        """세션 구독"""
        if session_id not in self.session_subscriptions:
            self.session_subscriptions[session_id] = set()

        self.session_subscriptions[session_id].add(connection_id)

        # Redis에도 구독
        await self.event_bus.subscribe(f"session:{session_id}")

    async def broadcast_to_session(
        self,
        session_id: str,
        message: dict,
        exclude_connection: str = None
    ):
        """세션의 모든 연결에 브로드캐스트"""
        if session_id not in self.session_subscriptions:
            return

        connections = self.session_subscriptions[session_id]

        # 병렬 전송
        tasks = []
        for conn_id in connections:
            if conn_id != exclude_connection:
                if conn_id in self.connections:
                    tasks.append(
                        self._send_to_connection(conn_id, message)
                    )

        await asyncio.gather(*tasks, return_exceptions=True)
```

### 3. Event Bus (Redis)

```python
# services/realtime/event_bus.py
import aioredis

class EventBus:
    def __init__(self):
        self.redis = None
        self.pubsub = None
        self.subscriptions = {}

    async def connect(self):
        self.redis = await aioredis.create_redis_pool(
            'redis://localhost',
            encoding='utf-8'
        )
        self.pubsub = self.redis.pubsub()

    async def publish(self, channel: str, message: dict):
        """이벤트 발행"""
        await self.redis.publish(
            channel,
            json.dumps(message)
        )

    async def subscribe(self, channel: str, handler):
        """채널 구독"""
        await self.pubsub.subscribe(channel)

        # 구독 처리 루프
        async def listen():
            async for message in self.pubsub.listen():
                if message['type'] == 'message':
                    data = json.loads(message['data'])
                    await handler(data)

        task = asyncio.create_task(listen())
        self.subscriptions[channel] = task
```

### 4. ConversationService 통합

```python
# conversation_service.py 수정
async def _trigger_ai_response(self, ...):
    # 기존 코드...

    async for event in self.stream_turn(ai_request, bg_tasks):
        # 기존: 로그만
        # logger.debug(f"AI-to-AI response event: {event[:100]}...")

        # 개선: 실시간 브로드캐스트
        await self.broadcast_manager.broadcast_event(
            session_id=world_session_id,
            event_type=EventType.STREAM_TOKEN,
            data={
                "sender_id": target_ai_id,
                "sender_name": target_name,
                "content": event
            }
        )
```

## 🎨 프론트엔드 통합

### React Hook

```javascript
// hooks/useWorldSessionWebSocket.js
import { useEffect, useRef, useState } from 'react';

export const useWorldSessionWebSocket = (sessionId) => {
  const ws = useRef(null);
  const [connected, setConnected] = useState(false);
  const [messages, setMessages] = useState([]);
  const reconnectTimeout = useRef(null);

  useEffect(() => {
    if (!sessionId) return;

    const connect = () => {
      ws.current = new WebSocket(
        `${WS_BASE_URL}/ws/world_session`
      );

      ws.current.onopen = () => {
        setConnected(true);
        // 세션 구독
        ws.current.send(JSON.stringify({
          type: 'subscribe',
          sessionId: sessionId
        }));
      };

      ws.current.onmessage = (event) => {
        const message = JSON.parse(event.data);
        handleMessage(message);
      };

      ws.current.onclose = () => {
        setConnected(false);
        // 자동 재연결
        reconnectTimeout.current = setTimeout(connect, 3000);
      };
    };

    connect();

    return () => {
      clearTimeout(reconnectTimeout.current);
      ws.current?.close();
    };
  }, [sessionId]);

  const handleMessage = (message) => {
    switch (message.event) {
      case 'message.added':
        setMessages(prev => [...prev, message.data]);
        break;
      case 'stream.token':
        updateStreamingMessage(message.data);
        break;
      // ...
    }
  };

  return { connected, messages, sendMessage };
};
```

## 🚀 확장성 전략

### 1. 수평 확장
- **Redis Cluster**: Pub/Sub 분산
- **Load Balancer**: WebSocket Sticky Session
- **Connection Pool**: 서버별 연결 제한

### 2. 성능 최적화
- **Message Batching**: 100ms 단위 배치
- **Compression**: WebSocket 압축 활성화
- **Lazy Loading**: 필요한 세션만 구독

### 3. 장애 대응
- **Heartbeat**: 30초마다 연결 확인
- **Auto Reconnect**: 지수 백오프 재연결
- **Message Queue**: 오프라인시 메시지 큐잉

## 📈 예상 성능

### 단일 서버
- 동시 연결: 10,000개
- 메시지 처리: 100,000/초
- 지연시간: < 50ms

### 클러스터 (10대)
- 동시 연결: 100,000개
- 메시지 처리: 1,000,000/초
- 지연시간: < 100ms

## 🔒 보안 고려사항

1. **인증**: JWT 토큰 검증
2. **권한**: 세션 참여자만 구독 가능
3. **Rate Limiting**: 연결별 메시지 제한
4. **암호화**: TLS/SSL 필수

## 📋 구현 우선순위

### Phase 1: 기본 WebSocket (1주)
- [x] WebSocket 엔드포인트
- [ ] Session Manager
- [ ] 기본 브로드캐스트

### Phase 2: Redis 통합 (1주)
- [ ] Redis Pub/Sub
- [ ] Event Bus
- [ ] 분산 처리

### Phase 3: 프론트엔드 (1주)
- [ ] React Hook
- [ ] 자동 재연결
- [ ] 상태 관리

### Phase 4: 최적화 (2주)
- [ ] 성능 튜닝
- [ ] 모니터링
- [ ] 스케일링 테스트

---

*이 아키텍처는 Discord, Slack 등의 실시간 메시징 시스템을 참고하여 설계되었습니다.*