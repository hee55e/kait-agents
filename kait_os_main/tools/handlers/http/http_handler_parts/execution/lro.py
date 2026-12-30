import asyncio
import base64
import json
import logging
from typing import Any

import httpx

from kait_os_main.utils.logger import summarize_http_error_response, summarize_url_for_log

logger = logging.getLogger(__name__)


class HTTPLongRunningOperationMixin:
    """LRO (Long-Running Operation) orchestration and helpers."""

    async def _handle_async_operation(
        self,
        client: httpx.AsyncClient,
        initial_resp: httpx.Response,
        async_config: dict[str, Any],
        headers: dict[str, str],
        args: dict[str, Any],
        provider: dict[str, Any] | None = None,
        user_id=None,
        db=None,
    ) -> Any:
        """Long-Running Operation (LRO) 패턴 처리."""
        try:
            initial_data = initial_resp.json()
        except json.JSONDecodeError:
            if hasattr(self, "_build_http_failure"):
                return self._build_http_failure(
                    error_code="http_lro_initial_response_parse_error",
                    error_message="Failed to parse initial LRO response",
                    status_code=initial_resp.status_code,
                    url=getattr(initial_resp, "url", None),
                    response_preview=initial_resp.text,
                )
            return {"success": False, "ok": False, "status": "error", "error_code": "http_lro_initial_response_parse_error", "error": initial_resp.text[:500]}

        rendered_error = None
        if hasattr(self, "_render_json_contract_error"):
            rendered_error = self._render_json_contract_error(initial_data, provider)
        if rendered_error is not None:
            return rendered_error

        cfg = self._extract_lro_config(async_config)
        operation_id = self._get_nested_value(initial_data, cfg["operation_path"])
        if not operation_id:
            if hasattr(self, "_build_http_failure"):
                return self._build_http_failure(
                    error_code="http_lro_missing_operation_id",
                    error_message=f"Operation identifier not found at path '{cfg['operation_path']}'",
                    detail={"operation_path": cfg["operation_path"]},
                )
            return {"success": False, "ok": False, "status": "error", "error_code": "http_lro_missing_operation_id", "error": f"Operation identifier not found at path '{cfg['operation_path']}'"}

        logger.info("[HTTP LRO] Started async operation: %s", operation_id)
        poll_url = self._render_lro_url(cfg["poll_url_template"], operation_id, args)

        elapsed = 0
        while elapsed < cfg["max_wait"]:
            await asyncio.sleep(cfg["poll_interval"])
            elapsed += cfg["poll_interval"]
            logger.info("[HTTP LRO] Polling... (%ss elapsed)", elapsed)

            outcome = await self._poll_lro_once(
                client,
                poll_url=poll_url,
                headers=headers,
                args=args,
                operation_id=operation_id,
                cfg=cfg,
                elapsed=elapsed,
                provider=provider,
                user_id=user_id,
                db=db,
            )
            if outcome is not None:
                return outcome

        if hasattr(self, "_build_http_failure"):
            return self._build_http_failure(
                error_code="http_lro_timeout",
                error_message=f"HTTP LRO operation timed out after {cfg['max_wait']}s",
                detail={"max_wait_seconds": cfg["max_wait"], "operation_id": operation_id},
            )
        return {"success": False, "ok": False, "status": "error", "error_code": "http_lro_timeout", "error": f"Operation timed out after {cfg['max_wait']}s"}

    def _extract_lro_config(self, async_config: dict[str, Any]) -> dict[str, Any]:
        failure_values = async_config.get("failure_values")
        if isinstance(failure_values, list):
            normalized_failure_values = [value for value in failure_values if value is not None]
        else:
            normalized_failure_values = []

        failure_value = async_config.get("failure_value")
        if failure_value is not None and failure_value not in normalized_failure_values:
            normalized_failure_values.append(failure_value)

        return {
            "poll_url_template": async_config.get("poll_url_template", ""),
            "poll_method": str(async_config.get("poll_method") or "GET").upper(),
            "poll_body_template": async_config.get("poll_body_template"),
            "operation_path": async_config.get("operation_path", "name"),
            "completion_field": async_config.get("completion_field", "done"),
            "completion_value": async_config.get("completion_value"),
            "failure_value": async_config.get("failure_value"),
            "failure_values": normalized_failure_values,
            "failure_path": async_config.get("failure_path"),
            "result_path": async_config.get("result_path"),
            "result_url_template": async_config.get("result_url_template"),
            "poll_interval": async_config.get("poll_interval_seconds", 10),
            "max_wait": async_config.get("max_wait_seconds", 300),
            "download_result": async_config.get("download_result", False),
            "download_url_template": async_config.get("download_url_template"),
            "download_query_params": async_config.get("download_query_params", {}),
            "error_message_path": async_config.get("error_message_path"),
        }

    def _render_lro_url(self, template: str, operation_id: Any, args: dict[str, Any]) -> str:
        url = template.replace("${operation_name}", str(operation_id))
        for key, value in args.items():
            url = url.replace(f"${{{key}}}", str(value))
        return url

    async def _send_lro_poll_request(
        self,
        client: httpx.AsyncClient,
        *,
        poll_url: str,
        headers: dict[str, str],
        args: dict[str, Any],
        operation_id: Any,
        cfg: dict[str, Any],
        user_id=None,
        db=None,
    ) -> httpx.Response:
        method = str(cfg.get("poll_method") or "GET").upper()
        if method == "POST":
            body_template = cfg.get("poll_body_template")
            body = self._render_lro_body_template(body_template, operation_id, args) if isinstance(body_template, dict) else None
            if hasattr(self, "_resolve_value_templates_async"):
                body = await self._resolve_value_templates_async(body, args, user_id, db)
            await self._release_db_transaction_before_remote_wait(db)
            return await client.post(poll_url, headers=headers, json=body or {})
        await self._release_db_transaction_before_remote_wait(db)
        return await client.get(poll_url, headers=headers)

    def _render_lro_body_template(self, template: dict[str, Any], operation_id: Any, args: dict[str, Any]) -> dict[str, Any]:
        rendered = json.loads(json.dumps(template))

        def render_value(value: Any) -> Any:
            if isinstance(value, str):
                result = value.replace("${operation_name}", str(operation_id))
                for key, arg_value in (args or {}).items():
                    result = result.replace(f"${{{key}}}", str(arg_value))
                return result
            if isinstance(value, list):
                return [render_value(item) for item in value]
            if isinstance(value, dict):
                return {key: render_value(item) for key, item in value.items()}
            return value

        return render_value(rendered)

    async def _poll_lro_once(
        self,
        client: httpx.AsyncClient,
        *,
        poll_url: str,
        headers: dict[str, str],
        args: dict[str, Any],
        operation_id: Any,
        cfg: dict[str, Any],
        elapsed: int,
        provider: dict[str, Any] | None = None,
        user_id=None,
        db=None,
    ) -> Any | None:
        try:
            poll_resp = await self._send_lro_poll_request(
                client,
                poll_url=poll_url,
                headers=headers,
                args=args,
                operation_id=operation_id,
                cfg=cfg,
                user_id=user_id,
                db=db,
            )
            if poll_resp.status_code >= 400:
                if hasattr(self, "_build_http_failure"):
                    return self._build_http_failure(
                        error_code="http_lro_poll_status_error",
                        error_message=f"HTTP LRO poll failed with status {poll_resp.status_code}",
                        status_code=poll_resp.status_code,
                        url=getattr(poll_resp, "url", poll_url),
                        response_preview=poll_resp.text,
                        detail={"operation_id": operation_id},
                    )
                return {"success": False, "ok": False, "status": "error", "error_code": "http_lro_poll_status_error", "error": poll_resp.text[:500]}

            poll_data = poll_resp.json()
            rendered_error = None
            if hasattr(self, "_render_json_contract_error"):
                rendered_error = self._render_json_contract_error(poll_data, provider)
            if rendered_error is not None:
                return rendered_error

            field_value = self._get_nested_value(poll_data, cfg["completion_field"])
            explicit_failure = self._resolve_explicit_lro_failure(poll_data, cfg, field_value)
            if explicit_failure is not None:
                return explicit_failure

            failure_values = cfg.get("failure_values") or []
            if failure_values and field_value in failure_values:
                return self._build_lro_failure_payload(field_value, poll_data, cfg)

            completion_value = cfg["completion_value"]
            is_done = (field_value == completion_value) if completion_value is not None else bool(field_value)
            if not is_done:
                return None

            logger.info("[HTTP LRO] Operation completed after %ss", elapsed)
            return await self._build_lro_success_payload(
                client,
                poll_data=poll_data,
                headers=headers,
                args=args,
                operation_id=operation_id,
                cfg=cfg,
                provider=provider,
            )
        except Exception as e:
            logger.warning("[HTTP LRO] Poll error: error_type=%s", type(e).__name__)
            return None

    def _build_lro_failure_payload(self, field_value: Any, poll_data: dict[str, Any], cfg: dict[str, Any]) -> str:
        error_msg = "Unknown error"
        error_message_path = str(cfg.get("error_message_path") or "").strip()
        if error_message_path:
            error_msg = self._get_nested_value(poll_data, error_message_path) or error_msg
        if error_msg == "Unknown error":
            error_msg = self._get_nested_value(poll_data, "error.message") or error_msg
        logger.error(
            "[HTTP LRO] Operation failed: failure_field=%s error_value_type=%s",
            cfg.get("completion_field"),
            type(error_msg).__name__,
        )
        return json.dumps({"success": False, "error": error_msg, "status": field_value}, ensure_ascii=False, indent=2)

    async def _build_lro_success_payload(
        self,
        client: httpx.AsyncClient,
        *,
        poll_data: dict[str, Any],
        headers: dict[str, str],
        args: dict[str, Any],
        operation_id: Any,
        cfg: dict[str, Any],
        provider: dict[str, Any] | None = None,
    ) -> str:
        download_url = self._resolve_download_url(poll_data, args, operation_id, cfg)
        if cfg["download_result"] and download_url:
            logger.info("[HTTP LRO] Downloading result from: %s", summarize_url_for_log(download_url))
            download_payload = await self._download_with_same_client(
                client,
                download_url,
                headers,
                cfg["download_query_params"],
            )
            if download_payload:
                response_payload = {
                    "success": True,
                    "result": download_url,
                    "downloaded_data": download_payload["data"],
                }
                content_type = download_payload.get("content_type")
                if content_type:
                    response_payload["downloaded_mime_type"] = content_type
                return json.dumps(response_payload, ensure_ascii=False, indent=2)
            logger.warning("[HTTP LRO] Download failed, returning URL only")

        result_url = self._resolve_result_url(args, operation_id, cfg)
        if result_url:
            logger.info("[HTTP LRO] Fetching final JSON result from: %s", summarize_url_for_log(result_url))
            fetched_result = await self._fetch_result_payload(client, result_url, headers, provider)
            if fetched_result is not None:
                return fetched_result
            logger.warning("[HTTP LRO] Final JSON result fetch failed, falling back to poll payload")

        if download_url:
            return json.dumps({"success": True, "result": download_url}, ensure_ascii=False, indent=2)
        return json.dumps(poll_data, ensure_ascii=False, indent=2)

    def _resolve_download_url(
        self,
        poll_data: dict[str, Any],
        args: dict[str, Any],
        operation_id: Any,
        cfg: dict[str, Any],
    ) -> str | None:
        template = cfg["download_url_template"]
        if template:
            return self._render_lro_url(template, operation_id, args)

        result_path = cfg["result_path"]
        if not result_path:
            return None

        result = self._get_nested_value(poll_data, result_path)
        if result and isinstance(result, str) and result.startswith("http"):
            return result
        return None

    def _resolve_result_url(
        self,
        args: dict[str, Any],
        operation_id: Any,
        cfg: dict[str, Any],
    ) -> str | None:
        template = cfg.get("result_url_template")
        if not template:
            return None
        return self._render_lro_url(str(template), operation_id, args)

    async def _fetch_result_payload(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        provider: dict[str, Any] | None = None,
    ) -> str | None:
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code >= 400:
                logger.error("[HTTP LRO] Final result fetch failed: %s", summarize_http_error_response(resp))
                return None

            content_type = resp.headers.get("content-type", "").lower()
            if "application/json" in content_type:
                payload = resp.json()
                rendered_error = None
                if hasattr(self, "_render_json_contract_error"):
                    rendered_error = self._render_json_contract_error(payload, provider)
                if rendered_error is not None:
                    return rendered_error
                return json.dumps(payload, ensure_ascii=False, indent=2)

            return resp.text
        except Exception as exc:
            logger.warning("[HTTP LRO] Final result fetch error: error_type=%s", type(exc).__name__)
            return None

    def _resolve_explicit_lro_failure(
        self,
        poll_data: dict[str, Any],
        cfg: dict[str, Any],
        field_value: Any,
    ) -> str | None:
        failure_path = str(cfg.get("failure_path") or "").strip()
        if not failure_path:
            return None

        failure_value = self._get_nested_value(poll_data, failure_path)
        if not self._has_lro_failure_value(failure_value):
            return None

        if isinstance(failure_value, str):
            error_message = failure_value.strip() or "Unknown error"
        else:
            error_message = json.dumps(failure_value, ensure_ascii=False)
        logger.error(
            "[HTTP LRO] Operation failed via failure_path: path=%s error_value_type=%s",
            failure_path,
            type(failure_value).__name__,
        )
        return json.dumps({"success": False, "error": error_message, "status": field_value}, ensure_ascii=False, indent=2)

    def _has_lro_failure_value(self, value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, (list, dict, tuple, set)):
            return len(value) > 0
        if isinstance(value, bool):
            return value
        return True

    async def _download_with_same_client(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        query_params: dict[str, str] | None = None,
    ) -> dict[str, str] | None:
        """
        동일한 httpx 클라이언트 세션으로 파일 다운로드 후 base64 반환

        일부 API(Google 등)는 동일 세션/인증 컨텍스트 내에서만 파일 다운로드 허용
        """
        try:
            download_url = url
            if query_params:
                separator = "&" if "?" in url else "?"
                params_str = "&".join(f"{k}={v}" for k, v in query_params.items())
                download_url = f"{url}{separator}{params_str}"

            logger.info("[HTTP LRO Download] Requesting: %s", summarize_url_for_log(download_url))
            logger.info("[HTTP LRO Download] Headers: %s", list(headers.keys()))

            current_url = download_url
            use_headers = headers
            max_redirects = 10

            for redirect_count in range(max_redirects):
                resp = await client.get(current_url, headers=use_headers, follow_redirects=False)
                logger.info("[HTTP LRO Download] Response #%s: %s", redirect_count + 1, resp.status_code)

                if resp.status_code in (301, 302, 303, 307, 308):
                    redirect_url = resp.headers.get("location")
                    if not redirect_url:
                        logger.warning("[HTTP LRO Download] Redirect without location header")
                        return None

                    from urllib.parse import urljoin, urlparse

                    if not redirect_url.startswith("http"):
                        redirect_url = urljoin(current_url, redirect_url)

                    original_host = urlparse(current_url).netloc
                    redirect_host = urlparse(redirect_url).netloc
                    if original_host != redirect_host:
                        logger.info("[HTTP LRO Download] Cross-origin redirect, removing auth headers")
                        use_headers = {}

                    current_url = redirect_url
                    logger.info(
                        "[HTTP LRO Download] Following redirect to: %s",
                        summarize_url_for_log(current_url),
                    )
                    continue

                if resp.status_code == 200:
                    content_length = len(resp.content)
                    logger.info("[HTTP LRO Download] Success! Downloaded %s bytes", content_length)
                    content_type = str(resp.headers.get("content-type") or "").split(";", 1)[0].strip() or None
                    return {
                        "data": base64.b64encode(resp.content).decode("utf-8"),
                        "content_type": content_type or "",
                    }

                logger.error("[HTTP LRO Download] Failed: %s", summarize_http_error_response(resp))
                return None

            logger.error("[HTTP LRO Download] Too many redirects")
            return None

        except Exception as e:
            logger.error("[HTTP LRO Download] Error: error_type=%s", type(e).__name__)
            return None

    def _get_nested_value(self, data: dict[str, Any], path: str) -> Any:
        """
        점(.) 구분 경로로 중첩된 값 추출
        예: "response.video.uri" → data["response"]["video"]["uri"]
        배열 인덱스 지원: "items[0].name" → data["items"][0]["name"]
        """
        if not path:
            return None

        current: Any = data
        parts = path.replace("]", "").split(".")

        for part in parts:
            if not current:
                return None

            if "[" in part:
                key, index_str = part.split("[", 1)
                try:
                    index = int(index_str)
                    current = current.get(key, [])
                    if isinstance(current, list) and 0 <= index < len(current):
                        current = current[index]
                    else:
                        return None
                except (ValueError, TypeError):
                    return None
            else:
                if isinstance(current, dict):
                    current = current.get(part)
                else:
                    return None

        return current
