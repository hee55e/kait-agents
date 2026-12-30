from __future__ import annotations

from typing import Any

COMMON_PROVIDER_METADATA: dict[str, dict[str, Any]] = {
    "http": {
        "name": "HTTP / REST API",
        "description": "외부 REST API를 호출합니다. GET, POST, PUT, DELETE 등 HTTP 메서드를 지원합니다.",
        "category": "common",
        "icon": "globe",
        "aliases": ["https"],
        "examples": ["OpenAI API", "Slack Webhook", "자체 백엔드 API"],
        "required_fields": ["url_template"],
        "optional_fields": ["http_method", "headers", "body_template", "response_path", "query_params"],
        "field_schemas": {
            "url_template": {
                "type": "string",
                "label": "URL Template",
                "placeholder": "https://api.example.com/v1/endpoint",
                "help": "URL에 동적 값을 넣으려면 ${변수명}를 사용하세요. 예: https://api.example.com/users/${user_id}",
            },
            "http_method": {
                "type": "select",
                "label": "HTTP Method",
                "options": ["GET", "POST", "PUT", "DELETE", "PATCH"],
                "default": "POST",
            },
            "headers": {
                "type": "json",
                "label": "Headers",
                "placeholder": '{"Authorization": "Bearer ${API_KEY}", "Content-Type": "application/json"}',
                "help": "API 키 같은 비밀 값은 ${API_KEY} 형식으로 환경변수를 참조하세요. 환경변수는 Settings에서 설정할 수 있습니다.",
            },
            "body_template": {
                "type": "json",
                "label": "Body Template",
                "placeholder": '{"query": "${query}", "limit": 10}',
                "help": "POST/PUT 요청의 body입니다. Input Schema에서 정의한 파라미터를 ${param_name}으로 참조할 수 있습니다.",
            },
            "query_params": {
                "type": "json",
                "label": "Query Parameters",
                "placeholder": '{"api_key": "${API_KEY}"}',
                "help": "URL 쿼리 파라미터입니다.",
            },
            "response_path": {
                "type": "string",
                "label": "Response Path",
                "placeholder": "data.result",
                "help": "API 응답에서 특정 필드만 추출하고 싶을 때 사용합니다. 예: data.items[0].name",
            },
        },
        "default_template": {
            "tool_provider": {
                "provider_type": "http",
                "url_template": "https://api.example.com/v1/endpoint",
                "http_method": "POST",
                "headers": {"Authorization": "Bearer ${API_KEY}", "Content-Type": "application/json"},
                "body_template": {"query": "${query}"},
            },
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "검색할 내용"}},
                "required": ["query"],
            },
        },
    },
    "websocket": {
        "name": "WebSocket",
        "description": "실시간 양방향 통신이 필요한 경우 사용합니다.",
        "category": "common",
        "icon": "zap",
        "aliases": ["ws", "wss"],
        "examples": ["실시간 채팅", "스트리밍 데이터", "실시간 알림"],
        "required_fields": ["url_template"],
        "optional_fields": ["headers", "payload", "message_template", "send_message", "body_preprocessor"],
        "field_schemas": {
            "url_template": {
                "type": "string",
                "label": "WebSocket URL Template",
                "placeholder": "wss://api.example.com/ws",
                "help": "WebSocket 서버 URL입니다. wss:// 또는 ws://로 시작합니다. legacy 'url' 필드도 동작하지만 신규 도구는 url_template을 사용합니다.",
            },
            "headers": {
                "type": "json",
                "label": "Connection Headers",
                "help": "연결 시 전송할 헤더입니다. ${env.KEY}, ${inputs.value} 템플릿을 지원합니다.",
            },
            "payload": {
                "type": "json",
                "label": "Payload Template",
                "help": "전송할 메시지 템플릿입니다. HTTP body_template과 동일한 템플릿/첨부 규칙을 사용합니다.",
            },
            "message_template": {
                "type": "json",
                "label": "Legacy Message Template",
                "help": "기존 websocket 도구 호환용 별칭입니다. 신규 도구는 payload를 사용합니다.",
            },
            "send_message": {
                "type": "boolean",
                "label": "Send Message",
                "default": True,
                "help": "false면 연결만 열고 첫 서버 응답만 수신합니다.",
            },
            "body_preprocessor": {
                "type": "json",
                "label": "Payload Preprocessor",
                "help": "remove_empty_fields 등 HTTP body_preprocessor와 같은 전처리 규칙을 적용합니다.",
            },
        },
        "default_template": {
            "tool_provider": {
                "provider_type": "websocket",
                "url_template": "wss://api.example.com/ws",
                "send_message": True,
                "payload": {"message": "${inputs.message}"},
            },
            "input_schema": {
                "type": "object",
                "properties": {"message": {"type": "string", "description": "전송할 메시지"}},
                "required": ["message"],
            },
        },
    },
    "graphql": {
        "name": "GraphQL",
        "description": "GraphQL 엔드포인트를 호출합니다. 유연한 쿼리가 가능합니다.",
        "category": "common",
        "icon": "database",
        "examples": ["GitHub API", "Shopify API", "Hasura"],
        "required_fields": ["url", "query"],
        "optional_fields": ["headers", "variables"],
        "field_schemas": {
            "url": {
                "type": "string",
                "label": "GraphQL Endpoint",
                "placeholder": "https://api.example.com/graphql",
                "help": "GraphQL 엔드포인트 URL입니다.",
            },
            "query": {
                "type": "textarea",
                "label": "GraphQL Query",
                "placeholder": "query GetUser($id: ID!) { user(id: $id) { name email } }",
                "help": "실행할 GraphQL 쿼리입니다.",
            },
            "headers": {"type": "json", "label": "Headers", "help": "인증 헤더 등을 설정합니다."},
            "variables": {
                "type": "json",
                "label": "Variables Template",
                "help": "쿼리 변수 템플릿입니다. ${param}으로 동적 값을 전달합니다.",
            },
        },
        "default_template": {
            "tool_provider": {
                "provider_type": "graphql",
                "url": "https://api.example.com/graphql",
                "query": "query GetData($query: String!) { search(query: $query) { id name } }",
                "headers": {"Authorization": "Bearer ${API_KEY}"},
                "variables": {"query": "${query}"},
            },
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "검색어"}},
                "required": ["query"],
            },
        },
    },
    "sse": {
        "name": "Server-Sent Events",
        "description": "서버에서 클라이언트로 실시간 이벤트 스트림을 받습니다.",
        "category": "common",
        "icon": "radio",
        "examples": ["실시간 알림", "주식 시세", "뉴스 피드"],
        "required_fields": ["url"],
        "optional_fields": ["headers"],
        "field_schemas": {
            "url": {
                "type": "string",
                "label": "SSE Endpoint",
                "placeholder": "https://api.example.com/events",
                "help": "SSE 이벤트를 제공하는 엔드포인트 URL입니다.",
            },
            "headers": {"type": "json", "label": "Headers", "help": "연결 시 전송할 헤더입니다."},
        },
        "default_template": {
            "tool_provider": {"provider_type": "sse", "url": "https://api.example.com/events"},
            "input_schema": {"type": "object", "properties": {}, "required": []},
        },
    },
    "native": {
        "name": "Native Python",
        "description": "서버에서 직접 Python 코드를 실행합니다. 복잡한 로직이나 데이터 처리에 적합합니다.",
        "category": "common",
        "icon": "cpu",
        "examples": ["데이터 변환", "계산", "파일 처리"],
        "required_fields": ["module", "function"],
        "optional_fields": ["handler"],
        "field_schemas": {
            "module": {
                "type": "string",
                "label": "Python Module",
                "placeholder": "tools.handlers.my_handler",
                "help": "실행할 Python 모듈 경로입니다.",
            },
            "function": {
                "type": "string",
                "label": "Function Name",
                "placeholder": "execute",
                "help": "모듈 내 실행할 함수 이름입니다.",
            },
            "handler": {
                "type": "string",
                "label": "Handler Type",
                "placeholder": "bash_executor",
                "help": "내장 핸들러 이름입니다. (bash_executor, world_session_handler 등)",
            },
        },
        "default_template": {
            "tool_provider": {"provider_type": "native", "module": "tools.handlers.custom", "function": "execute"},
            "input_schema": {
                "type": "object",
                "properties": {"data": {"type": "string", "description": "처리할 데이터"}},
                "required": ["data"],
            },
        },
    },
    "direct": {
        "name": "Direct Provider",
        "description": "Direct Provider를 UTCP 도구로 실행합니다 (manifest 기반).",
        "category": "system",
        "icon": "bolt",
        "examples": ["로컬 데이터 변환", "저수준 커스텀 런타임 호출"],
        "required_fields": ["direct_type"],
        "optional_fields": ["config", "operation_field", "operation"],
        "field_schemas": {
            "direct_type": {
                "type": "string",
                "label": "Direct Type",
                "placeholder": "transform",
                "help": "실행할 Direct Provider 타입입니다.",
            },
            "operation_field": {
                "type": "string",
                "label": "Operation Field",
                "placeholder": "operation",
                "help": "도구 입력에서 사용할 operation 필드 이름입니다.",
            },
            "operation": {
                "type": "string",
                "label": "Default Operation",
                "placeholder": "json_to_yaml",
                "help": "단일 operation만 지원하는 경우 기본값으로 사용합니다.",
            },
            "config": {
                "type": "json",
                "label": "Provider Config",
                "placeholder": '{"pretty_print": true}',
                "help": "Direct Provider 초기화 설정입니다.",
            },
        },
        "default_template": {
            "tool_provider": {"provider_type": "direct", "direct_type": "transform"},
            "input_schema": {
                "type": "object",
                "properties": {
                    "input": {"type": "string", "description": "입력 데이터"},
                    "operation": {"type": "string", "description": "실행할 operation"},
                },
                "required": ["input", "operation"],
            },
        },
    },
}
