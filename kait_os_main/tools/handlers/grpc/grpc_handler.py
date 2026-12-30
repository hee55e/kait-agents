# kait_os_main/tools/handlers/grpc_handler.py
"""
gRPC 프로토콜 핸들러

gRPC 서비스와 통신하기 위한 핸들러.
Protobuf 메시지 직렬화/역직렬화 및 Unary/Streaming RPC 지원.

참조:
- UTCP 스펙: docs/UTCP/Provider Types/gRPC Provider (WIP).md
- 구현 가이드: docs/UTCP_HANDLER_IMPLEMENTATION_GUIDE.md

주의:
- grpcio 라이브러리 필요: pip install grpcio grpcio-tools
- Protobuf 스키마 필요 (동적 로드 또는 사전 컴파일)
"""

import logging
from typing import Any

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class GRPCHandler(BaseHandler):
    """
    gRPC 프로토콜 처리 전용 핸들러

    특징:
    - 고성능 RPC 프로토콜
    - Protobuf 직렬화
    - Unary/Streaming 지원
    - TLS/인증 지원

    제약사항:
    - Protobuf 스키마 필요 (현재는 JSON over gRPC로 간소화)
    - grpcio 라이브러리 의존성
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"grpc"}
    CATEGORY = "simple"

    def __init__(self, timeout_seconds: int = 30):
        """
        Args:
            timeout_seconds: gRPC 호출 타임아웃
        """
        self.timeout_seconds = timeout_seconds
        self._grpc_available = self._check_grpc_availability()

    def _check_grpc_availability(self) -> bool:
        """
        grpcio 라이브러리 설치 여부 확인

        Returns:
            grpc 사용 가능 여부
        """
        try:
            import grpc

            return True
        except ImportError:
            logger.warning("[gRPC] grpcio not installed. Install with: pip install grpcio grpcio-tools")
            return False

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
    ) -> Any:
        """
        gRPC 서비스 호출

        Args:
            provider: UTCP tool_provider 정의
            args: 도구 인자 (Protobuf 메시지로 변환됨)
            manual: 전체 UTCP 매뉴얼 (선택적)
            context: 실행 컨텍스트 (HandlerRegistry 호출 시 제공)

        Returns:
            gRPC 응답 (구조화 payload)
        """
        if not self._grpc_available:
            return {"success": False, "error": "[gRPC] Error: grpcio library not installed"}

        # gRPC 연결 정보 추출
        host = provider.get("host")
        port = provider.get("port")
        service_name = provider.get("service_name")
        method_name = provider.get("method_name")

        if not all([host, port, service_name, method_name]):
            return {"success": False, "error": "[gRPC] Missing required fields: host, port, service_name, method_name"}

        use_ssl = provider.get("use_ssl", False)
        target = f"{host}:{port}"

        logger.info(f"[gRPC] Calling {service_name}.{method_name} at {target}")

        try:
            # gRPC 호출 실행
            result = await self._make_grpc_call(
                target=target,
                service_name=service_name,
                method_name=method_name,
                args=args,
                use_ssl=use_ssl,
            )

            return result

        except Exception as e:
            logger.error(f"[gRPC] Execution failed: {e}", exc_info=True)
            return {"success": False, "error": f"[gRPC] Execution error: {str(e)}"}

    async def _make_grpc_call(
        self,
        target: str,
        service_name: str,
        method_name: str,
        args: dict[str, Any],
        use_ssl: bool,
    ) -> dict[str, Any]:
        """
        실제 gRPC 호출 수행

        현재 구현: JSON over gRPC (간소화)
        향후 개선: Protobuf 동적 로드 또는 Reflection API 사용

        Args:
            target: gRPC 서버 주소 (host:port)
            service_name: 서비스 이름
            method_name: 메서드 이름
            args: 인자 (JSON)
            use_ssl: SSL 사용 여부

        Returns:
            gRPC 응답 (JSON)
        """

        import grpc

        # 채널 생성
        if use_ssl:
            credentials = grpc.ssl_channel_credentials()
            channel = grpc.aio.secure_channel(target, credentials)
        else:
            channel = grpc.aio.insecure_channel(target)

        try:
            # ⚠️ 현재 간소화된 구현: JSON over gRPC
            # 실제 환경에서는 Protobuf 스키마 필요
            #
            # 완전한 구현을 위해서는:
            # 1. .proto 파일에서 동적으로 메시지 타입 로드
            # 2. grpc.reflection 사용하여 서비스 디스커버리
            # 3. google.protobuf.json_format 사용하여 JSON <-> Protobuf 변환

            # 임시 구현: gRPC-JSON transcoding 가정
            # (실제로는 protobuf가 필요하므로 에러 메시지 반환)
            return {
                "error": "gRPC handler requires Protobuf schema",
                "message": "Full gRPC support requires .proto files or reflection API",
                "workaround": "Consider using HTTP/REST API or implement custom stub",
                "requested_call": f"{service_name}.{method_name}",
                "args": args,
            }

            # 향후 완전한 구현 예시:
            # ```python
            # # Reflection을 통한 서비스 디스커버리
            # stub = await self._get_dynamic_stub(channel, service_name)
            #
            # # JSON을 Protobuf 메시지로 변환
            # request_message = await self._json_to_proto(args, method_name)
            #
            # # gRPC 호출
            # response = await stub.UnaryUnary(
            #     f"/{service_name}/{method_name}",
            #     request_serializer=...,
            #     response_deserializer=...
            # )(request_message, metadata=metadata, timeout=self.timeout_seconds)
            #
            # # Protobuf를 JSON으로 변환
            # return self._proto_to_json(response)
            # ```

        finally:
            await channel.close()


# ============================================================================
# 향후 완전한 gRPC 구현을 위한 참조 코드 (주석)
# ============================================================================
#
# 완전한 gRPC 핸들러 구현을 위해 필요한 기능:
#
# 1. Protobuf 동적 로드
# ```python
# from google.protobuf import descriptor_pool, message_factory
# from google.protobuf.json_format import Parse, MessageToDict
#
# async def _load_proto_dynamically(self, proto_file: str):
#     """
#     .proto 파일에서 동적으로 메시지 타입 로드
#     """
#     # protoc 컴파일 없이 런타임에 proto 로드
#     pool = descriptor_pool.DescriptorPool()
#     # ... proto 파싱 로직
# ```
#
# 2. gRPC Reflection API
# ```python
# from grpc_reflection.v1alpha import reflection_pb2, reflection_pb2_grpc
#
# async def _discover_services(self, channel):
#     """
#     gRPC 서버의 Reflection API를 통해 서비스 디스커버리
#     """
#     stub = reflection_pb2_grpc.ServerReflectionStub(channel)
#     # ... 서비스 목록 조회
# ```
#
# 3. 동적 Stub 생성
# ```python
# async def _get_dynamic_stub(self, channel, service_name):
#     """
#     런타임에 동적으로 gRPC Stub 생성
#     """
#     # grpc.experimental.dynamic_stub 사용
#     pass
# ```
#
# 4. JSON <-> Protobuf 변환
# ```python
# from google.protobuf.json_format import Parse, MessageToDict
#
# def _json_to_proto(self, json_data: dict, message_type):
#     return Parse(json.dumps(json_data), message_type())
#
# def _proto_to_json(self, proto_message):
#     return MessageToDict(proto_message, preserving_proto_field_name=True)
# ```
#
# 참고 자료:
# - gRPC Python: https://grpc.io/docs/languages/python/
# - Reflection: https://github.com/grpc/grpc/blob/master/doc/server-reflection.md
# - Dynamic gRPC: https://github.com/grpc/grpc/tree/master/examples/python/dynamic_codegen
