import asyncio
import base64
import json
import logging
import os
import re
from typing import Any
from urllib.parse import quote_plus

from kait_os_main.config.loaders.env_integration import env_resolver
from kait_os_main.tools.processing.schema_utils import apply_schema_defaults, get_input_schema
from kait_os_main.utils.logger import summarize_tool_args

logger = logging.getLogger(__name__)


class HTTPRequestBuildingMixin:
    """Request URL/header/query/body construction for HTTP handler."""

    @staticmethod
    async def _release_db_transaction_before_remote_wait(db: Any | None) -> None:
        """Return any checked-out connection before an external provider wait."""
        if db is None:
            return
        in_transaction = getattr(db, "in_transaction", None)
        if not callable(in_transaction) or not in_transaction():
            return
        await db.rollback()

    async def _resolve_runtime_env_value(
        self,
        env_key: str,
        *,
        user_id=None,
        db=None,
    ) -> str | None:
        if user_id and db:
            try:
                from kait_os_main.services.connector_handlers import connector_registry

                connector_value = await connector_registry.get_runtime_env_value(db=db, user_id=user_id, env_key=env_key)
                if connector_value:
                    logger.info("[HTTP] Resolved env key '%s' via connector runtime auth", env_key)
                    return str(connector_value)
            except Exception as exc:
                logger.debug(
                    "[HTTP] Connector runtime env resolution failed for '%s': error_type=%s",
                    env_key,
                    type(exc).__name__,
                )

        env_value = await env_resolver.get(key=env_key, user_id=user_id, db=db)
        if env_value is not None and str(env_value) != "":
            return str(env_value)

        env_value = os.environ.get(env_key)
        if env_value is not None and env_value != "":
            return env_value

        return None

    async def _resolve_env_placeholders_in_text(
        self,
        template: str,
        *,
        user_id=None,
        db=None,
    ) -> tuple[str, list[str]]:
        resolved = str(template or "")
        missing: list[str] = []
        env_pattern = re.compile(r"\$\{env\.([^}]+)\}")
        for match in env_pattern.finditer(resolved):
            env_key = match.group(1)
            env_value = await self._resolve_runtime_env_value(env_key, user_id=user_id, db=db)
            if env_value is None or str(env_value) == "":
                if env_key not in missing:
                    missing.append(env_key)
                continue
            resolved = resolved.replace(match.group(0), str(env_value))
        return resolved, missing

    async def _resolve_google_service_account_access_token(
        self,
        auth_config: dict[str, Any],
        *,
        user_id=None,
        db=None,
    ) -> tuple[str | None, list[str]]:
        service_account_template = str(
            auth_config.get("service_account_json") or "${env.GOOGLE_VERTEX_SERVICE_ACCOUNT_JSON}"
        )
        service_account_payload, missing = await self._resolve_env_placeholders_in_text(
            service_account_template,
            user_id=user_id,
            db=db,
        )
        if missing:
            return None, missing

        try:
            service_account_info = json.loads(service_account_payload)
        except json.JSONDecodeError as exc:
            raise ValueError("google_service_account auth requires service_account_json to resolve to valid JSON") from exc
        if not isinstance(service_account_info, dict) or service_account_info.get("type") != "service_account":
            raise ValueError("google_service_account auth requires a service account JSON object")

        scopes = auth_config.get("scopes")
        if not isinstance(scopes, list) or not scopes:
            scopes = ["https://www.googleapis.com/auth/cloud-platform"]

        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        credentials = service_account.Credentials.from_service_account_info(
            service_account_info,
            scopes=[str(scope) for scope in scopes if str(scope).strip()],
        )
        await asyncio.to_thread(credentials.refresh, Request())
        token = getattr(credentials, "token", None)
        if not token:
            raise ValueError("google_service_account auth did not produce an access token")
        return str(token), []

    async def _resolve_url_template_expressions(
        self,
        url_template: str,
        args: dict[str, Any],
        user_id=None,
        db=None,
    ) -> tuple[str, list[str]]:
        """
        URL 템플릿 내 ${...} 표현식을 해석합니다.

        지원 패턴:
        - ${env.KEY}
        - ${inputs.key}
        """
        resolved = url_template
        missing_env_keys: list[str] = []

        env_pattern = re.compile(r"\$\{env\.([A-Za-z0-9_]+)\}")
        for match in env_pattern.finditer(url_template):
            env_key = match.group(1)
            env_value = await self._resolve_runtime_env_value(env_key, user_id=user_id, db=db)
            if env_value is None:
                missing_env_keys.append(env_key)
                continue
            resolved = resolved.replace(match.group(0), str(env_value))

        inputs_pattern = re.compile(r"\$\{inputs\.([^}]+)\}")
        for match in inputs_pattern.finditer(resolved):
            raw_path = match.group(1)
            resolved = resolved.replace(match.group(0), f"{{{raw_path}}}")

        bare_inputs_pattern = re.compile(r"\$\{([^}]+)\}")
        for match in bare_inputs_pattern.finditer(resolved):
            raw_path = match.group(1)
            if raw_path.startswith("env.") or raw_path.startswith("inputs."):
                continue
            resolved = resolved.replace(match.group(0), f"{{{raw_path}}}")

        return resolved, sorted(set(missing_env_keys))

    def _render_url(
        self,
        url_template: str,
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
    ) -> tuple[str, set[str]]:
        _ = manual
        path_params_used: set[str] = set()

        final_url = url_template
        placeholders = {match.group(1) for match in re.finditer(r"(?<!\$)\{([^{}]+)\}", url_template)}

        if placeholders:
            for key in placeholders:
                value = args.get(key)
                if value is None and "." in key and hasattr(self, "_get_nested_value"):
                    value = self._get_nested_value(args, key)
                if value is not None:
                    rendered_value = quote_plus(str(value))
                    path_params_used.add(key)
                    if "." in key:
                        path_params_used.add(key.split(".", 1)[0])
                else:
                    rendered_value = f"{{{key}}}"
                final_url = final_url.replace(f"{{{key}}}", rendered_value)

        return final_url, path_params_used

    async def _prepare_headers(
        self,
        raw_headers: dict[str, str],
        args: dict[str, Any],
        manual: dict[str, Any] | None = None,
        user_id=None,
        db=None,
        provider: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], list[str]]:
        headers: dict[str, str] = {}
        missing_env_keys: set[str] = set()

        connector_token = None
        metadata = (manual or {}).get("metadata", {})
        connector_id = metadata.get("connector_id")
        connector_type = metadata.get("connector_type")
        requires_access_token = any(
            isinstance(value, str) and "${ACCESS_TOKEN}" in value
            for value in raw_headers.values()
        )

        if requires_access_token and connector_id and connector_type == "rest" and user_id and db:
            try:
                from kait_os_main.services.connector_handlers import connector_registry

                connector_token = await connector_registry.get_runtime_access_token(
                    db=db,
                    user_id=user_id,
                    connector_id=connector_id,
                )
                if connector_token:
                    logger.info("[HTTP] Retrieved connector runtime token for %s", connector_id)
            except Exception as e:
                logger.warning(
                    "[HTTP] Failed to get connector runtime token for %s: error_type=%s",
                    connector_id,
                    type(e).__name__,
                )

        for key, value in raw_headers.items():
            if not isinstance(value, str):
                headers[key] = value
                continue

            resolved_value = value
            if "${ACCESS_TOKEN}" in resolved_value:
                if connector_token:
                    resolved_value = resolved_value.replace("${ACCESS_TOKEN}", connector_token)
                    logger.info("[HTTP] Injected connector token for %s", connector_id)
                else:
                    missing_env_keys.add("ACCESS_TOKEN")
                    logger.warning("[HTTP] Connector access token not available for %s", connector_id or "<unknown>")

            env_pattern = re.compile(r"\$\{env\.([^}]+)\}")
            for match in env_pattern.finditer(resolved_value):
                var_name = match.group(1)
                logger.debug("[HTTP] Attempting to resolve env variable: %s", var_name)
                env_value = await self._resolve_runtime_env_value(var_name, user_id=user_id, db=db)
                if env_value is not None and str(env_value) != "":
                    resolved_value = resolved_value.replace(match.group(0), str(env_value))
                else:
                    missing_env_keys.add(var_name)
                    logger.warning("[HTTP] Header env variable not found: %s", var_name)

            inputs_pattern = re.compile(r"\$\{inputs\.([^}]+)\}")
            for match in inputs_pattern.finditer(resolved_value):
                var_name = match.group(1)
                input_value = args.get(var_name)
                if input_value is not None:
                    resolved_value = resolved_value.replace(match.group(0), str(input_value))
                else:
                    logger.warning("[HTTP] Header input variable not found: %s", var_name)

            headers[key] = resolved_value

        auth_config = provider.get("auth") if isinstance(provider, dict) else None
        if isinstance(auth_config, dict):
            auth_type = str(auth_config.get("type") or "").strip().lower()
            if auth_type == "google_service_account":
                access_token, missing_auth_env_keys = await self._resolve_google_service_account_access_token(
                    auth_config,
                    user_id=user_id,
                    db=db,
                )
                missing_env_keys.update(missing_auth_env_keys)
                if access_token:
                    headers["Authorization"] = f"Bearer {access_token}"
                    logger.info("[HTTP] Injected Google service account bearer token")

        provider_config = (manual or {}).get("tool_provider", {}).get("config", {})
        if provider_config:
            mcp_servers = provider_config.get("mcpServers", {})
            for server_name, server_config in mcp_servers.items():
                auth_config = server_config.get("authentication")
                if not auth_config or auth_config.get("type") != "bearer":
                    continue

                token_template = auth_config.get("token")
                if token_template and token_template.startswith("${") and token_template.endswith("}"):
                    var_name = token_template[2:-1]
                    resolved_token = await env_resolver.get(key=var_name, user_id=user_id, db=db)
                    if resolved_token:
                        headers["Authorization"] = f"Bearer {resolved_token}"
                        logger.info("Injecting pre-defined Bearer token for MCP server '%s'", server_name)
                        break

        return headers, sorted(missing_env_keys)

    def _prepare_multipart_data(
        self,
        body: dict[str, Any],
        file_fields_config: dict[str, Any],
        manual: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _ = manual
        multipart_data: dict[str, Any] = {}

        for field_name, value in body.items():
            if value is None:
                continue

            if field_name in file_fields_config:
                file_config = file_fields_config[field_name]
                if file_config.get("decode_base64", False) and isinstance(value, str):
                    try:
                        file_bytes = base64.b64decode(value)
                        filename = file_config.get("filename", "file")
                        mime_type = "application/octet-stream"

                        mime_field = file_config.get("mime_field", "")
                        if isinstance(mime_field, str):
                            if mime_field.startswith("${") and mime_field.endswith("}"):
                                mime_var_path = mime_field[2:-1]
                                if mime_var_path.startswith("attachments") and hasattr(self, "_resolve_attachment_expression"):
                                    try:
                                        resolved_mime = self._resolve_attachment_expression(mime_var_path)
                                        if resolved_mime:
                                            mime_type = resolved_mime
                                    except Exception as exc:
                                        logger.debug("[HTTP Multipart] mime_field resolution failed: %s", exc)
                            elif mime_field:
                                mime_type = mime_field

                        ext_map = {
                            "image/jpeg": ".jpg",
                            "image/png": ".png",
                            "image/webp": ".webp",
                            "image/gif": ".gif",
                        }
                        ext = ext_map.get(mime_type, "")
                        if ext and not filename.endswith(ext):
                            filename = f"{filename}{ext}"

                        logger.info(
                            "[HTTP Multipart] File field '%s': %s (%s, %s bytes)",
                            field_name,
                            filename,
                            mime_type,
                            len(file_bytes),
                        )
                        multipart_data[field_name] = (filename, file_bytes, mime_type)
                        continue
                    except Exception as e:
                        logger.error("[HTTP Multipart] Failed to decode base64 for field '%s': %s", field_name, e)
                        multipart_data[field_name] = (None, str(value))
                        continue

            multipart_data[field_name] = (None, str(value))

        return multipart_data

    async def _prepare_query_params(
        self,
        args: dict[str, Any],
        manual: dict[str, Any] | None,
        path_params_to_exclude: set[str],
        provider: dict[str, Any] | None = None,
        user_id=None,
        db=None,
    ) -> dict[str, Any]:
        """
        쿼리 파라미터 준비.

        provider에 query/query_params 템플릿이 있으면 템플릿을 렌더링하고,
        없으면 args를 그대로 사용합니다.
        """
        query_template = None
        if provider:
            if isinstance(provider.get("query"), dict):
                query_template = provider.get("query")
            elif isinstance(provider.get("query_params"), dict):
                query_template = provider.get("query_params")

        if query_template:
            logger.info("[HTTP] Processing query template: %s", list(query_template.keys()))

            schema_prepared_args = apply_schema_defaults(args, get_input_schema(manual))
            rendered_params: dict[str, Any] = {}

            serializers = provider.get("query_param_serializers") if isinstance(provider, dict) else None
            serializers = serializers if isinstance(serializers, dict) else {}
            for key, value_template in query_template.items():
                if isinstance(value_template, str):
                    rendered_value = await self._render_query_param(value_template, schema_prepared_args, user_id, db)
                    if rendered_value is not None and rendered_value != "":
                        rendered_params[key] = self._apply_query_param_serializer(
                            key,
                            rendered_value,
                            serializers.get(key),
                        )
                elif value_template is not None:
                    rendered_params[key] = self._apply_query_param_serializer(
                        key,
                        value_template,
                        serializers.get(key),
                    )

            logger.info("[HTTP] Rendered query params: %s", list(rendered_params.keys()))
            return rendered_params

        params = dict(args) if args else {}

        schema = (manual or {}).get("inputs") or (manual or {}).get("parameters")
        if schema:
            props = schema.get("properties", {})
            for key, prop_schema in props.items():
                if key not in params and "default" in prop_schema:
                    params[key] = prop_schema["default"]

            allowed = set(props.keys())
            params = {k: v for k, v in params.items() if k in allowed}

        for key in path_params_to_exclude:
            params.pop(key, None)

        return params

    @staticmethod
    def _apply_query_param_serializer(field: str, value: Any, serializer: Any) -> Any:
        if not isinstance(serializer, dict):
            return value
        mode = str(serializer.get("mode") or "").strip()
        if mode != "join":
            raise ValueError(f"Unsupported query serializer mode for '{field}': {mode}")
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"Query serializer for '{field}' requires an array value")
        separator = serializer.get("separator")
        if not isinstance(separator, str) or not separator:
            raise ValueError(f"Query serializer for '{field}' requires a separator")
        return separator.join(str(item) for item in value)

    async def _render_query_param(self, template: str, args: dict[str, Any], user_id=None, db=None) -> Any:
        """
        쿼리 파라미터 값 렌더링.

        지원 패턴:
        - ${env.XXX}: 환경변수 (env_resolver 사용)
        - ${inputs.XXX}: 입력 인자
        """
        if not template.startswith("${") or not template.endswith("}"):
            return template

        var_path = template[2:-1]

        if var_path.startswith("env."):
            env_key = var_path[4:]
            env_value = await self._resolve_runtime_env_value(env_key, user_id=user_id, db=db)
            if env_value:
                return str(env_value)
            logger.warning("[HTTP] Query param env variable not found: %s", env_key)
            return None

        if var_path.startswith("inputs."):
            var_path = var_path[7:]

        value = args.get(var_path)
        if value is not None:
            if isinstance(value, (list, tuple)):
                return value
            return str(value)

        return None

    async def _resolve_value_templates_async(
        self,
        value: Any,
        args: dict[str, Any],
        user_id=None,
        db=None,
    ) -> Any:
        if isinstance(value, str):
            env_pattern = re.compile(r"\$\{env\.([^}]+)\}")
            resolved = value
            for match in env_pattern.finditer(value):
                env_key = match.group(1)
                env_value = await self._resolve_runtime_env_value(env_key, user_id=user_id, db=db)
                if env_value is not None and str(env_value) != "":
                    resolved = resolved.replace(match.group(0), str(env_value))
            return resolved
        if isinstance(value, list):
            return [await self._resolve_value_templates_async(item, args, user_id, db) for item in value]
        if isinstance(value, dict):
            return {
                key: await self._resolve_value_templates_async(item, args, user_id, db)
                for key, item in value.items()
            }
        return value

    def _prepare_form_urlencoded_body(self, body: dict[str, Any]) -> dict[str, str]:
        form_body: dict[str, str] = {}
        for key, value in (body or {}).items():
            if value is None:
                continue
            if isinstance(value, (dict, list)):
                form_body[key] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            elif isinstance(value, bool):
                form_body[key] = "true" if value else "false"
            else:
                form_body[key] = str(value)
        return form_body

    def _prepare_request_body(
        self,
        args: dict[str, Any],
        provider: dict[str, Any],
        manual: dict[str, Any] | None,
    ) -> dict[str, Any]:
        schema_prepared_args = apply_schema_defaults(args, get_input_schema(manual))

        body_template = provider.get("body_template")
        if not body_template:
            body = dict(args) if args else {}
            const_payload = provider.get("payload")
            if const_payload and isinstance(const_payload, dict):
                body.update(const_payload)
            return body

        logger.info("[HTTP] Processing body_template: %s", summarize_tool_args(body_template))
        logger.info("[HTTP] Template args: %s", summarize_tool_args(schema_prepared_args))

        body = self._render_template(body_template, schema_prepared_args)

        preprocessor = provider.get("body_preprocessor", {})
        if preprocessor:
            body = self._apply_body_preprocessor(body, preprocessor)

        overrides = provider.get("model_specific_overrides", {})
        model_name = schema_prepared_args.get("model") or args.get("model")

        if overrides and model_name and model_name in overrides:
            logger.info("[HTTP] Applying overrides for model: %s", model_name)
            model_config = overrides[model_name]
            remove_fields = model_config.get("remove_fields", [])
            for path in remove_fields:
                self._remove_field_at_path(body, path)

        unresolved = self._find_unresolved_expressions(body)
        if unresolved:
            error_msg = f"[HTTP] 미해석 템플릿 표현식 발견: {unresolved}. 필요한 입력값이 누락되었거나 첨부파일이 없습니다."
            logger.error(error_msg)
            raise ValueError(error_msg)

        tool_name = (manual or {}).get("name", "unknown")
        instances = body.get("instances", [{}])
        has_image = "image" in instances[0] if instances else False
        person_gen = body.get("parameters", {}).get("personGeneration", "N/A")
        logger.info("[HTTP] Tool=%s, has_image_in_body=%s, personGeneration=%s", tool_name, has_image, person_gen)
        logger.info("[HTTP] Rendered body: %s", summarize_tool_args(body))
        return body

    def _apply_body_preprocessor(self, body: dict[str, Any], preprocessor: dict[str, Any]) -> dict[str, Any]:
        """
        body_preprocessor 설정에 따라 요청 본문을 전처리합니다.

        지원 설정:
        - remove_empty_fields: 빈 문자열 값을 가진 필드의 부모 객체를 제거
        """
        remove_paths = preprocessor.get("remove_empty_fields", [])
        for path in remove_paths:
            body = self._remove_empty_at_path(body, path)
        return body

    def _remove_field_at_path(self, data: Any, path: str) -> None:
        """
        지정된 경로의 필드를 무조건 삭제합니다.
        경로 형식: "parent.child.field" 또는 "parent.list[*].field"
        """
        if not path:
            return
        self._remove_field_recursive(data, path.split("."))

    def _remove_field_recursive(self, data: Any, path_parts: list[str]) -> None:
        """재귀적으로 필드 삭제"""
        if not path_parts:
            return

        current_part = path_parts[0]
        remaining_parts = path_parts[1:]

        if "[*]" in current_part:
            key = current_part.replace("[*]", "")
            if isinstance(data, dict) and key in data and isinstance(data[key], list):
                for item in data[key]:
                    self._remove_field_recursive(item, remaining_parts)
            return

        if isinstance(data, dict) and current_part in data:
            if remaining_parts:
                self._remove_field_recursive(data[current_part], remaining_parts)
            else:
                del data[current_part]
                logger.debug("[HTTP override] Removed field: %s", current_part)

    def _remove_empty_at_path(self, data: Any, path: str) -> Any:
        """
        경로에 지정된 필드가 빈 문자열이면 해당 필드의 부모 객체를 제거합니다.

        경로 형식: "parent.child[*].field" (배열 와일드카드 지원)
        """
        if not path:
            return data

        path_parts = path.split(".")

        # Top-level leaf path must remove only that field, not the whole body.
        if len(path_parts) == 1 and isinstance(data, dict):
            key = path_parts[0]
            if key in data and data.get(key) == "":
                del data[key]
                logger.debug("[HTTP Preprocessor] Removed empty top-level field: %s", key)
            return data

        return self._remove_empty_recursive(data, path_parts)

    def _remove_empty_recursive(self, data: Any, path_parts: list[str]) -> Any:
        """재귀적으로 빈 값 경로를 찾아 부모 객체 제거"""
        if not path_parts:
            return data

        current_part = path_parts[0]
        remaining_parts = path_parts[1:]

        if "[*]" in current_part:
            key = current_part.replace("[*]", "")
            if isinstance(data, dict) and key in data and isinstance(data[key], list):
                new_array = []
                for item in data[key]:
                    processed = self._remove_empty_recursive(item, remaining_parts)
                    if processed is not None:
                        new_array.append(processed)
                data[key] = new_array
            return data

        if isinstance(data, dict) and current_part in data:
            if remaining_parts:
                result = self._remove_empty_recursive(data[current_part], remaining_parts)
                if result is None:
                    del data[current_part]
                    logger.debug("[HTTP Preprocessor] Removed empty field: %s", current_part)
                else:
                    data[current_part] = result
            elif data[current_part] == "":
                return None

        return data
