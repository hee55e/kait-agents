# KAIT Domain Development Guide

> **"Domain은 KAIT의 확장 단위입니다. Core를 수정하지 않고 새로운 능력을 추가합니다."**

---

## 1. 도메인이란 무엇인가?

### 1.1 정의

```
Domain = 특화된 문제 영역을 해결하는 독립적인 패키지

Core (보편)           →  Domain (특화)
─────────────────────────────────────────
GraphExecutor         →  arcade.play_loop (게임 AI)
UTCP ToolExecutor     →  bio.protein_fold (신약 개발)
SessionManager        →  robot.navigation (로봇 제어)
CapabilityProfile     →  finance.trading (금융 분석)
```

### 1.2 핵심 원칙

```
┌─────────────────────────────────────────────────────────────┐
│  황금률: Core는 Domain을 모른다. Domain은 Core를 안다.      │
└─────────────────────────────────────────────────────────────┘

✅ Domain → Core 임포트: 허용
❌ Core → Domain 임포트: 금지
❌ Domain → Domain 임포트: 금지 (커플링 방지)
```

### 1.3 도메인의 이점

| 관점 | 이점 |
|------|------|
| **개발자** | Core 이해 없이 비즈니스 로직에 집중 |
| **AI** | Manifest 규칙만 따르면 자동 통합 |
| **운영** | 도메인별 독립 배포/비활성화 가능 |
| **확장** | 새 도메인 추가 시 기존 코드 영향 없음 |

---

## 2. 도메인 구조 표준

### 2.1 디렉토리 레이아웃

```
domains/{domain_name}/
│
├── manifest.json          # [필수] 도메인 메타데이터
├── __init__.py            # [필수] 패키지 초기화
│
├── capabilities/          # [선택] UTCP 도구 정의
│   ├── {tool_name}.json   # 각 도구별 JSON 매뉴얼
│   └── ...
│
├── processors/            # [선택] Native 구현체
│   ├── __init__.py
│   └── {module}.py        # Python 로직
│
├── workflows/             # [선택] 실행 그래프
│   ├── {workflow}.json    # JSON 기반 워크플로우
│   └── {workflow}.py      # Python 기반 워크플로우
│
├── models/                # [선택] 도메인 전용 데이터 모델
│   └── {model}.py
│
├── tests/                 # [권장] 도메인 테스트
│   └── test_{module}.py
│
└── README.md              # [권장] 도메인 문서
```

### 2.2 manifest.json 스키마

```json
{
  "name": "DomainName",           // 필수: 표시 이름
  "version": "1.0.0",             // 필수: 시맨틱 버전
  "description": "설명",          // 필수: 한 줄 설명
  "icon": "icon-name",            // 선택: UI 아이콘
  "author": "작성자",             // 선택: 작성자/팀
  "tags": ["tag1", "tag2"],       // 선택: 검색용 태그

  "dependencies": {               // 선택: 외부 의존성
    "python": ["package1"],       // pip 패키지
    "system": ["binary1"]         // 시스템 바이너리
  },

  "capabilities": {               // 선택: 기능 플래그
    "requires_network": true,
    "requires_filesystem": false,
    "requires_gpu": false
  },

  "config_schema": {              // 선택: 설정 스키마
    "api_key": {"type": "string", "secret": true},
    "endpoint": {"type": "string", "default": "..."}
  }
}
```

---

## 3. 도메인 설계 워크플로우

### 3.1 Phase 1: 문제 정의

**질문 체크리스트:**

```
□ 이 도메인이 해결하는 핵심 문제는?
□ 주요 사용자(Human/AI)는 누구인가?
□ 입력은 무엇이고 출력은 무엇인가?
□ 외부 시스템/API 연동이 필요한가?
□ 실시간 처리가 필요한가?
□ 상태(State)를 유지해야 하는가?
```

**예시: Trading Domain**

```yaml
문제: 금융 시장 분석 및 자동 매매
사용자: AI 에이전트 (판단) + Human (승인)
입력: 시장 데이터, 뉴스, 포트폴리오
출력: 매매 신호, 리스크 분석, 실행 결과
외부 연동: 증권사 API, 뉴스 API
실시간: Yes (시세 스트리밍)
상태: Yes (포지션, 주문 내역)
```

### 3.2 Phase 2: 도구 설계

**UTCP 도구 분류:**

| 카테고리 | 역할 | 예시 |
|----------|------|------|
| **Perception** | 정보 수집 | get_market_data, fetch_news |
| **Analysis** | 데이터 처리 | calculate_indicators, analyze_sentiment |
| **Decision** | 판단 지원 | generate_signals, assess_risk |
| **Action** | 실행 | place_order, cancel_order |
| **State** | 상태 관리 | get_positions, update_portfolio |

**도구 설계 템플릿:**

```json
{
  "name": "{domain}_{verb}_{noun}",
  "description": "한 줄로 무엇을 하는지 명확히",

  "tool_provider": {
    "provider_type": "native | http | mcp | ...",
    // provider별 설정
  },

  "inputs": {
    "type": "object",
    "properties": {
      "required_param": {
        "type": "string",
        "description": "파라미터 설명"
      },
      "optional_param": {
        "type": "integer",
        "description": "설명",
        "default": 10
      }
    },
    "required": ["required_param"]
  },

  "outputs": {
    "type": "object",
    "properties": {
      "result": {"type": "..."},
      "metadata": {"type": "object"}
    }
  }
}
```

### 3.3 Phase 3: 워크플로우 설계

**그래프 패턴 라이브러리:**

```
1. Linear Pipeline (순차 처리)
   ┌─────┐   ┌─────┐   ┌─────┐
   │  A  │ → │  B  │ → │  C  │
   └─────┘   └─────┘   └─────┘

2. Parallel Fan-out (병렬 처리)
   ┌─────┐   ┌─────┐
   │  B  │   │     │
   ┌┴─────┴┐ │  D  │
   │   A   │→│     │
   └┬─────┬┘ └─────┘
   │  C  │
   └─────┘

3. Conditional Branch (조건 분기)
   ┌─────┐
   │  A  │
   └──┬──┘
      │ condition?
   ┌──┴──┐
   ↓     ↓
   B     C

4. Cyclic Loop (반복 처리)
   ┌─────┐   ┌─────┐
   │  A  │ → │  B  │ ─┐
   └─────┘   └──┬──┘  │
               │      │
               ↓      │
            ┌─────┐   │
            │check│ ──┘
            └──┬──┘
               ↓ done
            ┌─────┐
            │  C  │
            └─────┘

5. HITL Gate (Human-in-the-Loop)
   ┌─────┐   ┌──────┐   ┌─────┐
   │  A  │ → │ HITL │ → │  B  │
   └─────┘   │ Gate │   └─────┘
             └──────┘
              ↑ 승인 대기
```

**워크플로우 JSON 템플릿:**

```json
{
  "workflow_id": "{domain}.{workflow_name}",
  "name": "Human Readable Name",
  "description": "이 워크플로우가 하는 일",
  "version": "1.0.0",

  "graph": {
    "nodes": {
      "node_id": {
        "type": "tool_node | script_node | llm_node | hitl_node",
        "name": "Display Name",
        "config": { /* 노드별 설정 */ }
      }
    },

    "edges": [
      {"type": "linear", "source": "A", "target": "B"},
      {"type": "conditional", "source": "B", "conditions": [
        {"expression": "${B.result} == 'success'", "target": "C"},
        {"expression": "true", "target": "error_handler"}
      ]}
    ],

    "entry_node_id": "first_node"
  }
}
```

### 3.4 Phase 4: 구현

**Native 구현 패턴:**

```python
# domains/{domain}/processors/{module}.py

"""
Module Description
"""

from __future__ import annotations
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


# ============================================================
# State Management (필요시)
# ============================================================

class SessionManager:
    """Thread-safe session state manager"""
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._sessions = {}
        return cls._instance

    def get(self, session_id: str) -> Optional[Any]:
        return self._sessions.get(session_id)

    def set(self, session_id: str, data: Any) -> None:
        self._sessions[session_id] = data


_manager = SessionManager()


# ============================================================
# Tool Implementations
# ============================================================

def tool_name(
    required_param: str,
    optional_param: int = 10,
    session_id: Optional[str] = None,
    **kwargs  # UTCP 호환을 위해 항상 포함
) -> Dict[str, Any]:
    """
    도구 설명 (UTCP description과 일치)

    Args:
        required_param: 설명
        optional_param: 설명
        session_id: 세션 식별자

    Returns:
        결과 딕셔너리
    """
    try:
        # 1. 입력 검증
        if not required_param:
            return {"error": "required_param is required"}

        # 2. 비즈니스 로직
        result = do_something(required_param, optional_param)

        # 3. 상태 업데이트 (필요시)
        if session_id:
            _manager.set(session_id, result)

        # 4. 결과 반환
        return {
            "status": "success",
            "result": result,
            "metadata": {"session_id": session_id}
        }

    except Exception as e:
        logger.error(f"[{__name__}] Error: {e}")
        return {"error": str(e)}
```

### 3.5 Phase 5: 테스트

**테스트 체크리스트:**

```python
# domains/{domain}/tests/test_{module}.py

import pytest
import sys
import os

# 경로 설정
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))))
os.chdir(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))))


class TestDomainLoading:
    """도메인이 올바르게 로드되는지"""

    def test_domain_discovered(self):
        from services.system.domain_loader import load_domains, domain_registry
        load_domains()
        assert 'domain_name' in [d.name.lower() for d in domain_registry.list_domains()]

    def test_workflows_registered(self):
        from services.system.domain_loader import domain_registry
        workflows = domain_registry.list_workflows('domain_name')
        assert len(workflows) > 0

    def test_workflow_graph_valid(self):
        from services.system.domain_loader import domain_registry
        graph = domain_registry.get_workflow_graph('domain_name.workflow_id')
        assert 'nodes' in graph
        assert 'entry_node_id' in graph


class TestTools:
    """각 도구가 올바르게 작동하는지"""

    def test_tool_success(self):
        from domains.domain_name.processors.module import tool_name
        result = tool_name(required_param="test")
        assert result.get("status") == "success"

    def test_tool_error_handling(self):
        from domains.domain_name.processors.module import tool_name
        result = tool_name(required_param="")
        assert "error" in result


class TestWorkflows:
    """워크플로우 통합 테스트"""

    @pytest.mark.asyncio
    async def test_workflow_execution(self):
        # GraphExecutor를 사용한 실제 실행 테스트
        pass
```

---

## 4. 복잡한 도메인 설계 패턴

### 4.1 Multi-AI Orchestration

**시나리오: 여러 AI 모델이 협력하는 도메인**

```json
{
  "workflow_id": "research.collaborative_analysis",
  "graph": {
    "nodes": {
      "data_collector": {
        "type": "tool_node",
        "config": {"tool_name": "research_fetch_papers"}
      },

      "summarizer": {
        "type": "llm_node",
        "name": "Paper Summarizer",
        "config": {
          "provider": "anthropic",
          "model": "claude-sonnet-4-20250514",
          "system_prompt": "논문을 3줄로 요약하세요."
        }
      },

      "critic": {
        "type": "llm_node",
        "name": "Critical Reviewer",
        "config": {
          "provider": "openai",
          "model": "gpt-4o",
          "system_prompt": "요약의 논리적 허점을 찾으세요."
        }
      },

      "synthesizer": {
        "type": "llm_node",
        "name": "Final Synthesizer",
        "config": {
          "provider": "google",
          "model": "gemini-2.5-pro",
          "system_prompt": "요약과 비평을 종합하여 최종 인사이트를 도출하세요.",
          "input_map": {
            "summary": "${summarizer.output}",
            "critique": "${critic.output}"
          }
        }
      }
    },

    "edges": [
      {"source": "data_collector", "target": "summarizer"},
      {"source": "summarizer", "target": "critic"},
      {"source": "critic", "target": "synthesizer"}
    ]
  }
}
```

### 4.2 Stateful Long-Running Domain

**시나리오: 상태를 유지하며 장기 실행되는 도메인**

```python
# domains/trading/processors/portfolio_manager.py

from dataclasses import dataclass, field
from typing import Dict, List
import threading
import time


@dataclass
class Position:
    symbol: str
    quantity: float
    entry_price: float
    current_price: float = 0.0

    @property
    def pnl(self) -> float:
        return (self.current_price - self.entry_price) * self.quantity


@dataclass
class Portfolio:
    positions: Dict[str, Position] = field(default_factory=dict)
    cash: float = 100000.0
    created_at: float = field(default_factory=time.time)
    last_updated: float = field(default_factory=time.time)

    @property
    def total_value(self) -> float:
        position_value = sum(p.current_price * p.quantity for p in self.positions.values())
        return self.cash + position_value


class PortfolioManager:
    """
    Singleton portfolio state manager with persistence hooks.
    """
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._portfolios: Dict[str, Portfolio] = {}
        return cls._instance

    def get_or_create(self, user_id: str) -> Portfolio:
        if user_id not in self._portfolios:
            self._portfolios[user_id] = Portfolio()
        return self._portfolios[user_id]

    def execute_trade(self, user_id: str, symbol: str, quantity: float, price: float) -> Dict:
        portfolio = self.get_or_create(user_id)
        cost = quantity * price

        if cost > portfolio.cash:
            return {"error": "Insufficient funds"}

        portfolio.cash -= cost

        if symbol in portfolio.positions:
            pos = portfolio.positions[symbol]
            total_qty = pos.quantity + quantity
            pos.entry_price = (pos.entry_price * pos.quantity + price * quantity) / total_qty
            pos.quantity = total_qty
        else:
            portfolio.positions[symbol] = Position(symbol, quantity, price, price)

        portfolio.last_updated = time.time()

        return {
            "status": "executed",
            "symbol": symbol,
            "quantity": quantity,
            "price": price,
            "remaining_cash": portfolio.cash
        }
```

### 4.3 External System Integration

**시나리오: 외부 API와 깊게 통합되는 도메인**

```json
// domains/slack/capabilities/send_message.json
{
  "name": "slack_send_message",
  "description": "Send a message to a Slack channel",

  "tool_provider": {
    "provider_type": "http",
    "method": "POST",
    "url": "https://slack.com/api/chat.postMessage",
    "headers": {
      "Authorization": "Bearer ${env.SLACK_BOT_TOKEN}",
      "Content-Type": "application/json"
    },
    "body_template": {
      "channel": "${channel}",
      "text": "${message}",
      "blocks": "${blocks:[]}"
    }
  },

  "inputs": {
    "type": "object",
    "properties": {
      "channel": {"type": "string", "description": "Channel ID or name"},
      "message": {"type": "string", "description": "Message text"},
      "blocks": {"type": "array", "description": "Block Kit blocks (optional)"}
    },
    "required": ["channel", "message"]
  },

  "outputs": {
    "type": "object",
    "properties": {
      "ok": {"type": "boolean"},
      "ts": {"type": "string", "description": "Message timestamp"},
      "channel": {"type": "string"}
    }
  }
}
```

### 4.4 Real-time Streaming Domain

**시나리오: 실시간 데이터 스트림 처리**

```python
# domains/monitoring/processors/stream_handler.py

import asyncio
from typing import AsyncGenerator, Dict, Any
import logging

logger = logging.getLogger(__name__)


class StreamProcessor:
    """Real-time data stream processor"""

    def __init__(self):
        self._subscribers: Dict[str, asyncio.Queue] = {}

    async def subscribe(self, stream_id: str) -> AsyncGenerator[Dict, None]:
        """Subscribe to a data stream"""
        queue = asyncio.Queue()
        self._subscribers[stream_id] = queue

        try:
            while True:
                data = await queue.get()
                if data is None:  # Sentinel for shutdown
                    break
                yield data
        finally:
            self._subscribers.pop(stream_id, None)

    async def publish(self, stream_id: str, data: Dict[str, Any]) -> bool:
        """Publish data to a stream"""
        queue = self._subscribers.get(stream_id)
        if queue:
            await queue.put(data)
            return True
        return False

    async def process_and_forward(
        self,
        source_stream: AsyncGenerator,
        output_stream_id: str,
        transform_fn: callable
    ):
        """Process incoming stream and forward to output"""
        async for data in source_stream:
            transformed = transform_fn(data)
            await self.publish(output_stream_id, transformed)


# UTCP Tool Implementation
_processor = StreamProcessor()


async def start_stream_processing(
    source_type: str,
    source_config: Dict[str, Any],
    output_stream_id: str,
    **kwargs
) -> Dict[str, Any]:
    """Start processing a data stream"""

    # Create source based on type
    if source_type == "websocket":
        # WebSocket source implementation
        pass
    elif source_type == "kafka":
        # Kafka source implementation
        pass

    return {
        "status": "started",
        "output_stream_id": output_stream_id
    }
```

---

## 5. 도메인 품질 체크리스트

### 5.1 구조적 완성도

```
□ manifest.json이 유효한가?
□ 모든 capabilities/*.json이 스키마를 따르는가?
□ processors/에 __init__.py가 있는가?
□ 모든 native 함수가 **kwargs를 받는가?
□ workflows/*.json의 entry_node_id가 유효한가?
```

### 5.2 기능적 완성도

```
□ 각 도구가 독립적으로 테스트되었는가?
□ 에러 핸들링이 일관적인가?
□ 세션/상태 관리가 thread-safe한가?
□ 외부 의존성 없이 Mock 모드가 가능한가?
□ 워크플로우가 end-to-end로 실행되는가?
```

### 5.3 운영 준비도

```
□ 로깅이 적절히 구현되었는가?
□ 민감 정보가 ${env.VAR}로 처리되는가?
□ 타임아웃/리소스 제한이 설정되었는가?
□ README.md에 사용법이 문서화되었는가?
□ 의존성이 manifest.json에 명시되었는가?
```

---

## 6. 도메인 아이디어 템플릿

### 템플릿 A: 데이터 파이프라인

```yaml
Domain: data_pipeline
Purpose: ETL (Extract, Transform, Load) 자동화

Tools:
  - extract_from_source (DB, API, File)
  - transform_data (Clean, Normalize, Aggregate)
  - load_to_destination (DB, S3, API)
  - validate_schema
  - generate_report

Workflows:
  - daily_etl: 일일 배치 처리
  - realtime_sync: 실시간 동기화
  - backfill: 과거 데이터 복구
```

### 템플릿 B: 고객 서비스

```yaml
Domain: customer_service
Purpose: AI 기반 고객 지원

Tools:
  - classify_inquiry (문의 분류)
  - search_knowledge_base (FAQ 검색)
  - generate_response (응답 생성)
  - escalate_to_human (상담원 연결)
  - log_interaction (대화 기록)

Workflows:
  - auto_respond: 자동 응답 (간단한 문의)
  - assisted_respond: AI 보조 응답 (복잡한 문의)
  - quality_review: 응답 품질 검토
```

### 템플릿 C: 콘텐츠 생성

```yaml
Domain: content_studio
Purpose: 멀티미디어 콘텐츠 제작

Tools:
  - generate_outline (개요 생성)
  - write_draft (초안 작성)
  - generate_image (이미지 생성)
  - synthesize_voice (음성 합성)
  - compose_video (영상 조합)

Workflows:
  - blog_post: 블로그 포스트 제작
  - social_media: 소셜 콘텐츠 배치 생성
  - video_script: 영상 스크립트 + 자막
```

### 템플릿 D: 개발 자동화

```yaml
Domain: dev_automation
Purpose: 소프트웨어 개발 지원

Tools:
  - analyze_codebase (코드 분석)
  - generate_code (코드 생성)
  - run_tests (테스트 실행)
  - review_pr (PR 리뷰)
  - deploy_service (배포)

Workflows:
  - feature_development: 기능 개발 사이클
  - bug_fix: 버그 수정 워크플로우
  - refactoring: 리팩토링 지원
```

---

## 7. 혁신 가치 창출 프레임워크

### 7.1 가치 평가 매트릭스

새 도메인을 기획할 때:

| 질문 | 낮음 (1) | 중간 (3) | 높음 (5) |
|------|----------|----------|----------|
| **자동화 가치** | 수동이 더 빠름 | 비슷함 | 10x 이상 빠름 |
| **반복 빈도** | 월 1회 | 주 1회 | 일 10회+ |
| **전문성 필요** | 누구나 가능 | 교육 필요 | 전문가만 |
| **오류 영향** | 무시 가능 | 재작업 필요 | 치명적 손실 |
| **확장 가능성** | 단일 용도 | 유사 영역 | 범용적 |

**점수 해석:**
- 20+ : 우선 개발
- 15-19 : 검토 후 개발
- 10-14 : 낮은 우선순위
- <10 : 보류

### 7.2 혁신 사이클

```
┌─────────────────────────────────────────────────────────────┐
│                     KAIT Innovation Cycle                   │
│                                                             │
│   1. IDENTIFY        2. PROTOTYPE      3. VALIDATE         │
│   ┌─────────┐        ┌─────────┐       ┌─────────┐        │
│   │ 문제    │   →    │ Domain  │  →    │ 테스트  │        │
│   │ 발견    │        │ 구현    │       │ & 피드백│        │
│   └─────────┘        └─────────┘       └─────────┘        │
│        ↑                                    │              │
│        │          4. ITERATE               │              │
│        │          ┌─────────┐              │              │
│        └──────────│ 개선    │←─────────────┘              │
│                   │ & 확장  │                              │
│                   └─────────┘                              │
└─────────────────────────────────────────────────────────────┘
```

### 7.3 성공 측정

| 지표 | 측정 방법 |
|------|----------|
| **도입 속도** | 첫 도메인 → 프로덕션 배포까지 시간 |
| **재사용률** | 워크플로우/도구가 다른 도메인에서 참조되는 비율 |
| **자동화율** | 수동 개입 없이 완료되는 실행 비율 |
| **오류율** | 실패한 실행 / 전체 실행 |
| **확장 비용** | 새 도메인 추가 시 Core 수정 필요 여부 (0이 이상적) |

---

## 부록 A: 빠른 시작 명령어

```bash
# 1. 도메인 스캐폴딩 생성
mkdir -p domains/my_domain/{capabilities,processors,workflows,tests}
touch domains/my_domain/{manifest.json,__init__.py,README.md}
touch domains/my_domain/processors/__init__.py

# 2. 도메인 로딩 테스트
python -c "
import sys, os
os.chdir('kait_os_main')
sys.path.insert(0, '.')
from services.system.domain_loader import load_domains, domain_registry
load_domains()
print('Domains:', [d.name for d in domain_registry.list_domains()])
print('Workflows:', [w.workflow_id for w in domain_registry.list_workflows()])
"

# 3. 특정 도구 테스트
python -c "
from domains.my_domain.processors.module import my_tool
result = my_tool(param='test')
print(result)
"
```

---

## 부록 B: 참조 문서

- **Core 아키텍처**: `kait_os_main/CLAUDE.md`
- **UTCP 가이드**: `kait_os_main/utcp/UTCP_DEVELOPER_GUIDE.md`
- **노드 타입**: `automation/GRAPH_NODES_GUIDE.md`
- **그래프 빌더**: `automation/AI_GRAPH_BUILDER_GUIDE.md`
- **2편 전략**: `docs/통찰/KAIT_이원화_아키텍처_전략 2편.md`

---

> **"Domain은 KAIT의 언어입니다. 새로운 Domain을 만드는 것은 KAIT에게 새로운 단어를 가르치는 것입니다."**
