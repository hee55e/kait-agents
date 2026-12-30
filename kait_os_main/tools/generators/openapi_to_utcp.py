# 파일명: tools/generators/openapi_to_utcp.py
"""
OpenAPI Specification → UTCP 변환기

OpenAPI 3.x 스펙을 UTCP v4.1 매뉴얼로 변환합니다.
각 엔드포인트가 하나의 UTCP 도구가 됩니다.

사용법:
    converter = OpenAPIConverter()
    result = await converter.convert(openapi_spec_json)

    # 또는 특정 엔드포인트만
    result = await converter.convert_endpoint(spec, "/users", "get")
"""

import json
import logging
from typing import Any, cast

from kait_os_main.utils.json_utils import clone_json_value

from .base import UTCP_TEMPLATE, BaseConverter, ConversionResult, SourceType

logger = logging.getLogger(__name__)


class OpenAPIConverter(BaseConverter):
    """
    OpenAPI 3.x → UTCP 변환기

    Features:
    - OpenAPI 3.0/3.1 지원
    - 경로 파라미터, 쿼리 파라미터, 바디 자동 매핑
    - ${env.VAR} 패턴 자동 생성 (Authorization 헤더)
    - 스키마 참조($ref) 해석
    """

    # HTTP 메서드 → UTCP 메서드 매핑
    METHOD_MAP = {
        "get": "GET",
        "post": "POST",
        "put": "PUT",
        "patch": "PATCH",
        "delete": "DELETE",
        "head": "HEAD",
        "options": "OPTIONS",
    }

    # 보안 스키마 → 환경변수 키 매핑
    SECURITY_ENV_MAP = {
        "bearer": "API_TOKEN",
        "api_key": "API_KEY",
        "basic": "API_CREDENTIALS",
        "oauth2": "OAUTH_TOKEN",
    }

    async def convert(
        self,
        source: str,
        *,
        filter_paths: list[str] | None = None,
        filter_methods: list[str] | None = None,
        service_name: str | None = None,
    ) -> ConversionResult:
        """
        OpenAPI 스펙 전체를 UTCP 매뉴얼 목록으로 변환

        Args:
            source: OpenAPI JSON/YAML 문자열
            filter_paths: 변환할 경로 필터 (None이면 전체)
            filter_methods: 변환할 메서드 필터 (None이면 전체)
            service_name: 서비스 이름 접두사

        Returns:
            ConversionResult: 변환 결과 (utcp_manual은 리스트)
        """
        try:
            # JSON 파싱
            if source.strip().startswith("{"):
                spec = json.loads(source)
            else:
                # YAML 지원 (선택적)
                try:
                    import yaml

                    spec = yaml.safe_load(source)
                except ImportError:
                    return ConversionResult(
                        success=False, source_type=SourceType.OPENAPI, errors=["YAML parsing requires PyYAML package"]
                    )

            # OpenAPI 버전 확인
            openapi_version = spec.get("openapi", spec.get("swagger", ""))
            if not openapi_version:
                return ConversionResult(
                    success=False, source_type=SourceType.OPENAPI, errors=["Not a valid OpenAPI/Swagger specification"]
                )

            # 서비스 이름 추출
            if not service_name:
                info = spec.get("info", {})
                service_name = self.sanitize_name(info.get("title", "api"))

            # 서버 URL 추출
            base_url = self._extract_base_url(spec)

            # 보안 스키마 분석
            security_config = self._analyze_security(spec)

            # 엔드포인트 변환
            manuals = []
            all_env_keys = set()
            warnings = []

            paths = spec.get("paths", {})
            for path, path_item in paths.items():
                # 경로 필터
                if filter_paths and path not in filter_paths:
                    continue

                for method, operation in path_item.items():
                    # HTTP 메서드가 아닌 키 스킵
                    if method not in self.METHOD_MAP:
                        continue

                    # 메서드 필터
                    if filter_methods and method not in filter_methods:
                        continue

                    try:
                        manual, env_keys = self._convert_endpoint(
                            spec=spec,
                            path=path,
                            method=method,
                            operation=operation,
                            base_url=base_url,
                            service_name=service_name,
                            security_config=security_config,
                        )
                        manuals.append(manual)
                        all_env_keys.update(env_keys)
                    except Exception as e:
                        warnings.append(f"Failed to convert {method.upper()} {path}: {e}")

            if not manuals:
                return ConversionResult(
                    success=False,
                    source_type=SourceType.OPENAPI,
                    errors=["No endpoints found to convert"],
                    warnings=warnings,
                )

            return ConversionResult(
                success=True,
                utcp_manual=manuals,  # 리스트 반환
                source_type=SourceType.OPENAPI,
                detected_env_keys=sorted(all_env_keys),
                warnings=warnings,
            )

        except json.JSONDecodeError as e:
            return ConversionResult(success=False, source_type=SourceType.OPENAPI, errors=[f"Invalid JSON: {e}"])
        except Exception as e:
            logger.exception("OpenAPI conversion failed")
            return ConversionResult(success=False, source_type=SourceType.OPENAPI, errors=[f"Conversion failed: {e}"])

    async def convert_endpoint(
        self,
        source: str,
        path: str,
        method: str,
        service_name: str | None = None,
    ) -> ConversionResult:
        """
        단일 엔드포인트만 변환

        Args:
            source: OpenAPI 스펙
            path: 엔드포인트 경로
            method: HTTP 메서드

        Returns:
            ConversionResult: 단일 매뉴얼
        """
        try:
            spec = json.loads(source) if isinstance(source, str) else source

            paths = spec.get("paths", {})
            if path not in paths:
                return ConversionResult(success=False, errors=[f"Path '{path}' not found"])

            path_item = paths[path]
            method_lower = method.lower()

            if method_lower not in path_item:
                return ConversionResult(success=False, errors=[f"Method '{method}' not found for path '{path}'"])

            if not service_name:
                info = spec.get("info", {})
                service_name = self.sanitize_name(info.get("title", "api"))

            base_url = self._extract_base_url(spec)
            security_config = self._analyze_security(spec)

            manual, env_keys = self._convert_endpoint(
                spec=spec,
                path=path,
                method=method_lower,
                operation=path_item[method_lower],
                base_url=base_url,
                service_name=service_name,
                security_config=security_config,
            )

            return ConversionResult(
                success=True,
                utcp_manual=manual,
                source_type=SourceType.OPENAPI,
                detected_env_keys=sorted(env_keys),
            )

        except Exception as e:
            return ConversionResult(success=False, errors=[f"Conversion failed: {e}"])

    def _extract_base_url(self, spec: dict) -> str:
        """서버 기본 URL 추출"""
        servers = spec.get("servers", [])
        if servers:
            return servers[0].get("url", "").rstrip("/")

        # Swagger 2.0 호환
        host = spec.get("host", "")
        base_path = spec.get("basePath", "")
        schemes = spec.get("schemes", ["https"])

        if host:
            return f"{schemes[0]}://{host}{base_path}"

        return ""

    def _analyze_security(self, spec: dict) -> dict[str, Any]:
        """보안 스키마 분석"""
        security_schemes = spec.get("components", {}).get("securitySchemes", {})

        # Swagger 2.0 호환
        if not security_schemes:
            security_schemes = spec.get("securityDefinitions", {})

        result = {
            "headers": {},
            "env_keys": [],
        }

        for name, scheme in security_schemes.items():
            scheme_type = scheme.get("type", "").lower()
            scheme_in = scheme.get("in", "header")
            scheme_name = scheme.get("name", "Authorization")

            # Bearer 토큰
            if scheme_type == "http" and scheme.get("scheme", "").lower() == "bearer":
                env_key = f"{name.upper()}_TOKEN"
                result["headers"]["Authorization"] = f"Bearer ${{env.{env_key}}}"
                result["env_keys"].append(env_key)

            # API Key
            elif scheme_type == "apikey":
                env_key = f"{name.upper()}_API_KEY"
                if scheme_in == "header":
                    result["headers"][scheme_name] = f"${{env.{env_key}}}"
                result["env_keys"].append(env_key)

            # OAuth2
            elif scheme_type == "oauth2":
                env_key = f"{name.upper()}_TOKEN"
                result["headers"]["Authorization"] = f"Bearer ${{env.{env_key}}}"
                result["env_keys"].append(env_key)

        return result

    def _convert_endpoint(
        self,
        spec: dict,
        path: str,
        method: str,
        operation: dict,
        base_url: str,
        service_name: str,
        security_config: dict,
    ) -> tuple[dict[str, Any], set]:
        """단일 엔드포인트를 UTCP 매뉴얼로 변환"""
        env_keys = set(security_config.get("env_keys", []))

        # 기본 템플릿 복사
        manual = cast(dict[str, Any], clone_json_value(UTCP_TEMPLATE))

        # 이름 생성
        operation_id = operation.get("operationId", "")
        if operation_id:
            tool_name = self.sanitize_name(operation_id)
        else:
            # 경로에서 이름 생성
            path_parts = [p for p in path.split("/") if p and not p.startswith("{")]
            tool_name = f"{service_name}_{method}_{'_'.join(path_parts)}"
            tool_name = self.sanitize_name(tool_name)

        manual["name"] = tool_name
        manual["display_name"] = operation.get("summary", tool_name.replace("_", " ").title())
        manual["description"] = operation.get("description", operation.get("summary", ""))

        # 태그 → 카테고리
        tags = operation.get("tags", [])
        if tags:
            manual["category"] = self.sanitize_name(tags[0])
            manual["metadata"]["tags"] = tags

        # URL 템플릿 생성
        url_template = f"{base_url}{path}"

        # 경로 파라미터를 UTCP 형식으로 변환 ({param} 유지)
        # OpenAPI와 UTCP 모두 {param} 형식 사용

        manual["tool_provider"]["url_template"] = url_template
        manual["tool_provider"]["http_method"] = self.METHOD_MAP[method]

        # 헤더 설정
        headers = dict(security_config.get("headers", {}))
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json"
        manual["tool_provider"]["headers"] = headers

        # 파라미터 처리
        parameters = operation.get("parameters", [])
        properties = {}
        required = []
        query_params = {}

        for param in parameters:
            # $ref 해석
            if "$ref" in param:
                param = self._resolve_ref(spec, param["$ref"])

            param_name = param.get("name", "")
            param_in = param.get("in", "query")
            param_schema = param.get("schema", {"type": "string"})
            param_required = param.get("required", False)
            param_description = param.get("description", "")

            # UTCP inputs에 추가
            prop = self._schema_to_property(param_schema, param_description)
            properties[param_name] = prop

            if param_required:
                required.append(param_name)

            # 쿼리 파라미터는 별도 처리
            if param_in == "query":
                query_params[param_name] = f"${{inputs.{param_name}}}"

        # Request Body 처리
        request_body = operation.get("requestBody", {})
        if request_body:
            content = request_body.get("content", {})
            json_content = content.get("application/json", {})
            body_schema = json_content.get("schema", {})

            if "$ref" in body_schema:
                body_schema = self._resolve_ref(spec, body_schema["$ref"])

            # 스키마 속성을 inputs에 병합
            body_props = body_schema.get("properties", {})
            body_required = body_schema.get("required", [])

            for prop_name, prop_schema in body_props.items():
                properties[prop_name] = self._schema_to_property(prop_schema, prop_schema.get("description", ""))

            required.extend(body_required)

            # body_template 생성
            body_template = {}
            for prop_name in body_props:
                body_template[prop_name] = f"${{inputs.{prop_name}}}"

            manual["tool_provider"]["body_template"] = body_template

        # 쿼리 파라미터 설정
        if query_params:
            manual["tool_provider"]["query"] = query_params

        # inputs 설정
        manual["inputs"]["properties"] = properties
        manual["inputs"]["required"] = list(set(required))

        # 응답 스키마 처리
        responses = operation.get("responses", {})
        success_response = responses.get("200", responses.get("201", {}))

        if success_response:
            response_content = success_response.get("content", {})
            json_response = response_content.get("application/json", {})
            response_schema = json_response.get("schema", {})

            if "$ref" in response_schema:
                response_schema = self._resolve_ref(spec, response_schema["$ref"])

            if response_schema:
                manual["outputs"] = self._convert_schema_to_outputs(response_schema)

        # env_keys 설정
        manual["env_keys"] = sorted(env_keys)

        return manual, env_keys

    def _resolve_ref(self, spec: dict, ref: str) -> dict:
        """$ref 참조 해석"""
        if not ref.startswith("#/"):
            return {}

        parts = ref[2:].split("/")
        current = spec

        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return {}

        return current if isinstance(current, dict) else {}

    def _schema_to_property(self, schema: dict, description: str = "") -> dict:
        """OpenAPI 스키마를 UTCP property로 변환"""
        prop = {
            "type": schema.get("type", "string"),
            "description": description or schema.get("description", ""),
        }

        # 기본값
        if "default" in schema:
            prop["default"] = schema["default"]

        # enum
        if "enum" in schema:
            prop["enum"] = schema["enum"]

        # 숫자 제약
        if "minimum" in schema:
            prop["minimum"] = schema["minimum"]
        if "maximum" in schema:
            prop["maximum"] = schema["maximum"]

        # 배열
        if schema.get("type") == "array":
            items = schema.get("items", {"type": "string"})
            prop["items"] = {"type": items.get("type", "string")}

        return prop

    def _convert_schema_to_outputs(self, schema: dict) -> dict:
        """응답 스키마를 outputs로 변환"""
        outputs = {"type": schema.get("type", "object"), "properties": {}}

        if schema.get("type") == "object":
            for prop_name, prop_schema in schema.get("properties", {}).items():
                outputs["properties"][prop_name] = {
                    "type": prop_schema.get("type", "string"),
                    "description": prop_schema.get("description", ""),
                }

        return outputs
