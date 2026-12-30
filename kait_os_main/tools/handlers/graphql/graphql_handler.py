# kait_os_main/tools/handlers/graphql_handler.py
"""
GraphQL 프로토콜 핸들러

GraphQL API와 통신하기 위한 핸들러.
Query, Mutation, Subscription 지원.

참조:
- UTCP 스펙: docs/UTCP/Provider Types/GraphQL Provider (WIP).md
- 구현 가이드: docs/UTCP_HANDLER_IMPLEMENTATION_GUIDE.md
"""

import json
import logging
from typing import Any

import httpx

from kait_os_main.config.loaders.env_integration import env_resolver

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class GraphQLHandler(BaseHandler):
    """
    GraphQL 프로토콜 처리 전용 핸들러

    특징:
    - 정밀한 데이터 페칭
    - Query, Mutation, Subscription 지원
    - 타입 안전성 (스키마 기반)
    - 단일 엔드포인트
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"graphql"}
    CATEGORY = "simple"

    def __init__(self, timeout_seconds: int = 30):
        """
        Args:
            timeout_seconds: GraphQL 요청 타임아웃
        """
        self.timeout_seconds = timeout_seconds

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        context: HandlerContext | None = None,
    ) -> Any:
        """
        GraphQL 쿼리/뮤테이션 실행

        Args:
            provider: UTCP tool_provider 정의
            args: 도구 인자 (GraphQL 변수로 전달됨)
            manual: 전체 UTCP 매뉴얼 (선택적)

        Returns:
            GraphQL 응답 (구조화 payload)
        """
        url = provider.get("url")
        if not url:
            return {"success": False, "error": "[GraphQL] Missing URL in provider"}

        # GraphQL 작업 타입 (query, mutation, subscription)
        operation_type = provider.get("operation_type", "query")
        operation_name = provider.get("operation_name")

        # GraphQL 쿼리 문자열 우선순위:
        # 1. args에서 커스텀 쿼리 (사용자 지정)
        # 2. provider에서 정의된 쿼리
        # 3. 기본 쿼리 자동 생성
        query = args.pop("query", None) or provider.get("query")

        if not query:
            # GitHub 저장소 정보용 기본 쿼리 (owner, name이 있는 경우)
            if "owner" in args and "name" in args:
                query = """
                query($owner: String!, $name: String!) {
                    repository(owner: $owner, name: $name) {
                        name
                        description
                        url
                        stargazerCount
                        forkCount
                        primaryLanguage { name }
                        issues(states: OPEN) { totalCount }
                        pullRequests(states: OPEN) { totalCount }
                        createdAt
                        updatedAt
                    }
                }
                """
            # Countries API용 기본 쿼리 (code가 있는 경우)
            elif "code" in args and "countries.trevorblades" in url:
                query = """
                query($code: ID!) {
                    country(code: $code) {
                        name
                        native
                        capital
                        currency
                        languages { name native }
                        continent { name }
                        emoji
                        phone
                    }
                }
                """
            else:
                query = self._build_query_from_manual(manual, operation_type, operation_name)

        if not query:
            return {
                "success": False,
                "error": "[GraphQL] Missing GraphQL query. Provide 'query' in args/provider or use owner+name for default.",
            }

        # 헤더 준비
        headers = await self._prepare_headers(
            provider.get("headers", {}), provider.get("auth", {}), args, provider.get("header_fields", [])
        )

        # GraphQL 요청 본문
        payload = {"query": query, "variables": args}

        # operationName 추가 (선택적)
        if operation_name:
            payload["operationName"] = operation_name

        logger.info(f"[GraphQL] {operation_type.upper()} {operation_name or 'unnamed'} at {url}")
        logger.debug(f"[GraphQL] Query: {query[:200]}...")
        logger.debug(f"[GraphQL] Variables: {args}")

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(url, json=payload, headers=headers)

                # GraphQL은 200 OK로 에러도 반환할 수 있음
                result = self._process_response(response)
                return result

        except Exception as e:
            logger.error(f"[GraphQL] Execution failed: {e}", exc_info=True)
            return {"success": False, "error": f"[GraphQL] Execution error: {str(e)}"}

    def _build_query_from_manual(
        self, manual: dict[str, Any] | None, operation_type: str, operation_name: str | None
    ) -> str | None:
        """
        UTCP 매뉴얼에서 자동으로 GraphQL 쿼리 생성 (간단한 경우)

        Args:
            manual: UTCP 매뉴얼
            operation_type: query 또는 mutation
            operation_name: 작업 이름

        Returns:
            GraphQL 쿼리 문자열 (또는 None)
        """
        if not manual:
            return None

        # 출력 스키마에서 필드 추출
        outputs = manual.get("outputs", {})
        properties = outputs.get("properties", {})

        if not properties:
            return None

        # 간단한 쿼리 자동 생성
        # 예: query GetUser($id: String!) { user(id: $id) { name email } }
        fields = " ".join(properties.keys())

        # 입력 파라미터
        inputs = manual.get("inputs", {}).get("properties", {})
        variables = ", ".join(f"${key}: {self._json_type_to_graphql_type(prop)}" for key, prop in inputs.items())

        # 쿼리 인자
        args_str = ", ".join(f"{key}: ${key}" for key in inputs.keys())

        if operation_name:
            query = f"{operation_type} {operation_name}({variables}) {{ {operation_name}({args_str}) {{ {fields} }} }}"
        else:
            # 이름 없는 쿼리
            query = f"{{ {fields} }}"

        logger.debug(f"[GraphQL] Auto-generated query: {query}")
        return query

    def _json_type_to_graphql_type(self, prop: dict[str, Any]) -> str:
        """
        JSON Schema 타입을 GraphQL 타입으로 변환

        Args:
            prop: JSON Schema property 정의

        Returns:
            GraphQL 타입 문자열
        """
        json_type = prop.get("type", "string")
        mapping = {
            "string": "String",
            "number": "Float",
            "integer": "Int",
            "boolean": "Boolean",
            "object": "JSON",
            "array": "[String]",
        }
        graphql_type = mapping.get(json_type, "String")

        # 필수 필드 처리
        if prop.get("required"):
            graphql_type += "!"

        return graphql_type

    def _process_response(self, response: httpx.Response) -> dict[str, Any]:
        """
        GraphQL 응답 처리

        GraphQL 특징:
        - HTTP 200 OK로 에러도 반환 가능 (response.data.errors)
        - data와 errors 동시 존재 가능

        Args:
            response: httpx Response

        Returns:
            GraphQL 응답 (data + errors)
        """
        if response.status_code >= 400:
            return {"errors": [{"message": f"HTTP {response.status_code}: {response.text[:500]}"}]}

        try:
            result = response.json()

            # GraphQL 표준 응답 구조: {"data": {...}, "errors": [...]}
            if "errors" in result and result["errors"]:
                logger.warning(f"[GraphQL] Response contains errors: {result['errors']}")

            return result

        except json.JSONDecodeError as e:
            return {
                "errors": [{"message": f"Failed to parse GraphQL response: {e}", "raw_response": response.text[:500]}]
            }

    async def _prepare_headers(
        self, raw_headers: dict[str, str], auth_config: dict[str, Any], args: dict[str, Any], header_fields: list
    ) -> dict[str, str]:
        """
        HTTP 헤더 준비 (환경변수 치환 + 인증 + 동적 헤더)

        Args:
            raw_headers: provider.headers
            auth_config: provider.auth
            args: 도구 인자
            header_fields: args에서 헤더로 보낼 필드 목록

        Returns:
            준비된 헤더
        """
        headers = {
            "Content-Type": "application/json",  # GraphQL 표준
            "Accept": "application/json",
        }

        # 정적 헤더 처리
        for k, v in raw_headers.items():
            if isinstance(v, str) and v.startswith("${") and v.endswith("}"):
                var_name = v[2:-1]
                resolved_value = await env_resolver.get(key=var_name)
                if resolved_value:
                    headers[k] = str(resolved_value)
                else:
                    logger.warning(f"[GraphQL] Header variable not found: {var_name}")
            else:
                headers[k] = v

        # header_fields 처리
        for field in header_fields:
            if field in args:
                header_name = "X-" + field.replace("_", "-").title()
                headers[header_name] = str(args[field])

        # 인증 처리
        if auth_config:
            auth_type = auth_config.get("auth_type")

            if auth_type == "api_key":
                api_key = auth_config.get("api_key", "")
                api_key = await self._resolve_env_value(api_key)
                var_name = auth_config.get("var_name", "X-API-Key")
                headers[var_name] = api_key

            elif auth_type == "bearer":
                token = auth_config.get("token", "")
                token = await self._resolve_env_value(token)
                headers["Authorization"] = f"Bearer {token}"

            elif auth_type == "basic":
                import base64

                username = auth_config.get("username", "")
                password = auth_config.get("password", "")
                credentials = f"{username}:{password}"
                encoded = base64.b64encode(credentials.encode()).decode()
                headers["Authorization"] = f"Basic {encoded}"

        return headers

    async def _resolve_env_value(self, value: str) -> str:
        """
        환경변수 값 해석

        지원 형식:
        - ${env.VAR} - UTCP 표준
        - $VAR - 레거시

        Args:
            value: 환경변수 참조 문자열

        Returns:
            해석된 값
        """
        import os
        import re

        if not value:
            return value

        # ${env.VAR} 형식
        env_pattern = re.compile(r"\$\{env\.([^}]+)\}")
        match = env_pattern.match(value)
        if match:
            var_name = match.group(1)
            resolved = await env_resolver.get(key=var_name)
            if resolved:
                return str(resolved)
            # 시스템 환경변수 폴백
            return os.getenv(var_name, value)

        # $VAR 형식 (레거시)
        if value.startswith("$"):
            var_name = value[1:]
            resolved = await env_resolver.get(key=var_name)
            if resolved:
                return str(resolved)
            return os.getenv(var_name, value)

        return value
