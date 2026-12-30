from __future__ import annotations

from typing import Any

ADVANCED_PROVIDER_METADATA: dict[str, dict[str, Any]] = {
    "grpc": {
        "name": "gRPC",
        "description": "고성능 RPC 프로토콜입니다. 마이크로서비스 간 통신에 적합합니다.",
        "category": "advanced",
        "icon": "server",
        "examples": ["내부 마이크로서비스", "고성능 API"],
        "required_fields": ["host", "service", "method"],
        "optional_fields": ["proto_path", "metadata"],
        "field_schemas": {
            "host": {
                "type": "string",
                "label": "gRPC Host",
                "placeholder": "localhost:50051",
                "help": "gRPC 서버 호스트:포트입니다.",
            },
            "service": {
                "type": "string",
                "label": "Service Name",
                "placeholder": "myservice.MyService",
                "help": "호출할 gRPC 서비스 이름입니다.",
            },
            "method": {
                "type": "string",
                "label": "Method Name",
                "placeholder": "GetData",
                "help": "호출할 메서드 이름입니다.",
            },
        },
        "default_template": {
            "tool_provider": {
                "provider_type": "grpc",
                "host": "localhost:50051",
                "service": "myservice.MyService",
                "method": "GetData",
            },
            "input_schema": {"type": "object", "properties": {}, "required": []},
        },
    },
    "cli": {
        "name": "Command Line",
        "description": "서버에서 명령줄 명령을 실행합니다. 보안에 주의하세요.",
        "category": "advanced",
        "icon": "terminal",
        "examples": ["시스템 명령", "스크립트 실행"],
        "required_fields": ["command"],
        "optional_fields": ["args", "cwd", "env", "timeout"],
        "field_schemas": {
            "command": {
                "type": "string",
                "label": "Command",
                "placeholder": "python script.py",
                "help": "실행할 명령어입니다.",
            },
            "args": {"type": "json", "label": "Arguments", "help": "명령어 인자 배열입니다."},
            "timeout": {
                "type": "number",
                "label": "Timeout (seconds)",
                "default": 30,
                "help": "명령 실행 타임아웃입니다.",
            },
        },
        "default_template": {
            "tool_provider": {"provider_type": "cli", "command": "echo", "args": ["${message}"]},
            "input_schema": {
                "type": "object",
                "properties": {"message": {"type": "string", "description": "출력할 메시지"}},
                "required": ["message"],
            },
        },
    },
    "tcp": {
        "name": "TCP Socket",
        "description": "저수준 TCP 소켓 통신입니다. 레거시 시스템 연동에 사용됩니다.",
        "category": "advanced",
        "icon": "network",
        "examples": ["레거시 시스템", "IoT 장치"],
        "required_fields": ["host", "port"],
        "optional_fields": ["timeout"],
        "field_schemas": {
            "host": {"type": "string", "label": "Host", "placeholder": "192.168.1.100"},
            "port": {"type": "number", "label": "Port", "placeholder": "8080"},
        },
        "default_template": {
            "tool_provider": {"provider_type": "tcp", "host": "localhost", "port": 8080},
            "input_schema": {
                "type": "object",
                "properties": {"data": {"type": "string", "description": "전송할 데이터"}},
                "required": ["data"],
            },
        },
    },
    "udp": {
        "name": "UDP Socket",
        "description": "저수준 UDP 소켓 통신입니다. 빠른 데이터 전송에 사용됩니다.",
        "category": "advanced",
        "icon": "activity",
        "examples": ["게임 서버", "실시간 스트리밍"],
        "required_fields": ["host", "port"],
        "optional_fields": ["timeout"],
        "field_schemas": {
            "host": {"type": "string", "label": "Host", "placeholder": "192.168.1.100"},
            "port": {"type": "number", "label": "Port", "placeholder": "8080"},
        },
        "default_template": {
            "tool_provider": {"provider_type": "udp", "host": "localhost", "port": 8080},
            "input_schema": {
                "type": "object",
                "properties": {"data": {"type": "string", "description": "전송할 데이터"}},
                "required": ["data"],
            },
        },
    },
    "http_stream": {
        "name": "HTTP Stream",
        "description": "HTTP 스트리밍 응답을 처리합니다.",
        "category": "advanced",
        "icon": "download",
        "examples": ["대용량 파일 다운로드", "스트리밍 API"],
        "required_fields": ["url"],
        "optional_fields": ["headers", "http_method"],
        "field_schemas": {
            "url": {"type": "string", "label": "Stream URL", "placeholder": "https://api.example.com/stream"},
            "headers": {"type": "json", "label": "Headers"},
        },
        "default_template": {
            "tool_provider": {"provider_type": "http_stream", "url": "https://api.example.com/stream"},
            "input_schema": {"type": "object", "properties": {}, "required": []},
        },
    },
    "webrtc": {
        "name": "WebRTC",
        "description": "WebRTC를 통한 실시간 통신입니다.",
        "category": "advanced",
        "icon": "video",
        "examples": ["화상 통화", "화면 공유"],
        "required_fields": ["signaling_url"],
        "optional_fields": [],
        "field_schemas": {
            "signaling_url": {
                "type": "string",
                "label": "Signaling Server URL",
                "placeholder": "wss://signal.example.com",
            }
        },
        "default_template": {
            "tool_provider": {"provider_type": "webrtc", "signaling_url": "wss://signal.example.com"},
            "input_schema": {"type": "object", "properties": {}, "required": []},
        },
    },
}
