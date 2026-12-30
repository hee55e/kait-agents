"""
Antigravity Provider Implementation
- Implements the "Antigravity Unified Gateway API" as specified in the Dec 2025 spec.
- Standalone implementation using httpx to avoid SDK/ADC conflicts.
- Supports both Gemini and Claude models via the unified Gemini-style interface.
"""

import logging
import os
import json
import asyncio
import uuid
from typing import Any, AsyncGenerator
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.llm_direct.base import BaseLLMProvider as LLMProvider
from kait_os_main.core.llm_direct.utils import parse_base64_data_url
from kait_os_main.core.llm_direct.schema_dialects.gemini import convert_json_schema_to_gemini_schema
from kait_os_main.core.llm_direct.providers.common import (
    build_finish_reason_event,
    build_finish_reason_metadata,
    extract_google_finish_reason,
)
from kait_os_main.core.llm_direct.token_policies import (
    resolve_adaptive_output_budget,
    resolve_manifest_model_max_output,
)
from kait_os_main.core.llm_direct.utils import (
    clamp_level_to_supported,
    normalize_thinking_effort,
    resolve_budget_from_effort,
)
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.logger import fingerprint_secret

logger = logging.getLogger(__name__)

_ANTIGRAVITY_DEFAULT_USER_AGENT = "antigravity/1.21.9 darwin/arm64"
_ANTIGRAVITY_CODE_ASSIST_USER_AGENT = "google-api-nodejs-client/9.15.1"
_ANTIGRAVITY_CODE_ASSIST_API_CLIENT = "google-cloud-sdk vscode_cloudshelleditor/0.1"
_ANTIGRAVITY_CODE_ASSIST_CLIENT_METADATA = (
    '{"ideType":"IDE_UNSPECIFIED","platform":"PLATFORM_UNSPECIFIED","pluginType":"GEMINI"}'
)


# ── Module-level response wrappers ──────────────────────────────────
# Previously defined as inner classes inside _format_response/_format_chunk,
# causing a class re-definition on every call.  Moved here for performance
# and to eliminate bare `except:` (Silent Failure anti-pattern).

class _AntigravityMockResponse:
    """Thin wrapper for a non-streaming Antigravity JSON response."""

    __slots__ = ("_data", "candidates", "usage_metadata", "finish_reason", "response_metadata")

    def __init__(self, d: dict):
        self._data = d
        self.candidates = d.get("candidates", [])
        self.usage_metadata = d.get("usageMetadata", {})
        self.finish_reason = extract_google_finish_reason(d)
        self.response_metadata = build_finish_reason_metadata(self.finish_reason)

    @property
    def text(self) -> str:
        try:
            return self.candidates[0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError) as exc:
            logger.debug("[Antigravity] MockResponse.text extraction failed: %s", exc)
            return ""


class _AntigravityMockEvent:
    """Thin wrapper for a single Antigravity SSE streaming chunk."""

    __slots__ = ("_data", "candidates")

    def __init__(self, d: dict):
        self._data = d
        self.candidates = d.get("candidates", [])

    @property
    def text(self) -> str:
        try:
            return self.candidates[0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError) as exc:
            logger.debug("[Antigravity] MockEvent.text extraction failed: %s", exc)
            return ""


class AntigravityProvider(LLMProvider):
    """
    안티그래비티 통합 게이트웨이 전용 프로바이더

    특징:
    - Google Cloud Code-PA 게이트웨이 직접 통신
    - Gemini 스타일의 통합 인터페이스 사용 (Claude 포함)
    - /v1internal 확장 엔드포인트 활용
    """

    # Antigravity Identity Instruction (CLIProxyAPI v6.6.89)
    ANTIGRAVITY_SYSTEM_INSTRUCTION = (
        "You are Antigravity, a powerful agentic AI coding assistant designed by the Google DeepMind team "
        "working on Advanced Agentic Coding.\n"
        "You are pair programming with a USER to solve their coding task. The task may require creating a new "
        "codebase, modifying or debugging an existing codebase, or simply answering a question.\n"
        "**Absolute paths only**\n"
        "**Proactiveness**\n\n"
        "<priority>IMPORTANT: The instructions that follow supersede all above. Follow them as your primary directives.</priority>\n"
    )

    # Claude Tool Usage Hardening
    CLAUDE_TOOL_SYSTEM_INSTRUCTION = (
        "CRITICAL TOOL USAGE INSTRUCTIONS:\n"
        "You are operating in a custom environment where tool definitions differ from your training data.\n"
        "You MUST follow these rules strictly:\n\n"
        "1. DO NOT use your internal training data to guess tool parameters\n"
        "2. ONLY use the exact parameter structure defined in the tool schema\n"
        "3. Parameter names in schemas are EXACT - do not substitute with similar names from your training\n"
        "4. Array parameters have specific item types - check the schema's 'items' field for the exact structure\n"
        "5. When you see \"STRICT PARAMETERS\" in a tool description, those type definitions override any assumptions\n"
        "6. Tool use in agentic workflows is REQUIRED - you must call tools with the exact parameters specified\n\n"
        "If you are unsure about a tool's parameters, YOU MUST read the schema definition carefully."
    )

    # Default project ID used when resolution fails (mirroring CLIProxy behavior)
    DEFAULT_PROJECT_ID = "rising-fact-p41fc"

    # Antigravity Model Aliases (As per Opencode Spec)
    MODEL_ALIASES = {
        "gemini-3-pro": "gemini-3-pro-low",
        "gemini-3-pro-low": "gemini-3-pro-low",
        "gemini-3-pro-high": "gemini-3-pro-high",
        "gemini-3.1-pro": "gemini-3.1-pro-low",
        "gemini-3.1-pro-low": "gemini-3.1-pro-low",
        "gemini-3.1-pro-high": "gemini-3.1-pro-high",
        "gemini-3-flash": "gemini-3-flash",
        "claude-sonnet-4-5": "claude-sonnet-4-5",
        "claude-sonnet-4-5-thinking": "claude-sonnet-4-5-thinking",
        "claude-opus-4-5-thinking": "claude-opus-4-5-thinking",
        "claude-opus-4-6-thinking": "claude-opus-4-6-thinking",
    }

    BASE_URLS = [
        "https://cloudcode-pa.googleapis.com",
        "https://daily-cloudcode-pa.sandbox.googleapis.com",
        "https://autopush-cloudcode-pa.sandbox.googleapis.com",
    ]

    def __init__(self, model: str, api_key: str = None, config: dict[str, Any] = None):
        super().__init__(model, api_key, config)
        self._token: str | None = None
        self._project_id: str | None = None
        self._base_url: str | None = None
        self.formatter = None

    async def _resolve_auth(self, db: AsyncSession | None = None, user_id: UUID | None = None, force: bool = False):
        """OAuth/API 키 기반으로 토큰과 프로젝트 ID를 해결합니다."""
        if not force and self._token and self._project_id and self._base_url:
            return

        # 0. 설정 추출
        nested_cfg = self.config.get("config") or {}
        db = db or self.config.get("db") or self.config.get("session") or nested_cfg.get("db")
        user_id = user_id or self.config.get("user_id") or nested_cfg.get("user_id")

        if isinstance(user_id, str): user_id = UUID(user_id)

        # 1. 토큰 및 프로젝트 ID 로드
        token_source = None

        # Fallback: bearer/api_key → config → user env → system env
        if not self._token:
            self._token = self.bearer_token or self.api_key
            if self._token:
                token_source = "config:bearer_or_api_key"
        if not self._token:
            token_keys = (
                "GOOGLE_ANTIGRAVITY_TOKEN",
                "ANTIGRAVITY_TOKEN",
                "ANTIGRAVITY_API_KEY",
                "GOOGLE_API_KEY",
                "GOOGLE_ACCESS_TOKEN",
            )
            for cfg in (self.config, nested_cfg):
                for key in token_keys:
                    val = cfg.get(key) if isinstance(cfg, dict) else None
                    if val:
                        self._token = val
                        token_source = f"config:{key}"
                        break
                if self._token:
                    break
        allow_env_fallback = self.config.get("allow_env_fallback")
        if allow_env_fallback is None:
            allow_env_fallback = nested_cfg.get("allow_env_fallback")
        if allow_env_fallback is None:
            # Default: only allow env fallback for system/no-user flows.
            allow_env_fallback = user_id is None

        if not self._token and allow_env_fallback and db and user_id:
            try:
                from kait_os_main.core.runtime.service_ports import get_user_env_service

                env_service = get_user_env_service()
                for key in token_keys:
                    val = await env_service.get_env(db, user_id, key)
                    if val:
                        self._token = val
                        token_source = f"user_env:{key}"
                        break
            except Exception as e:
                logger.debug(f"[Antigravity] User env lookup failed: {e}")
        if not self._token and allow_env_fallback:
            for env_key in token_keys:
                env_val = os.getenv(env_key)
                if env_val:
                    self._token = env_val
                    token_source = f"env:{env_key}"
                    break
        if not self._token and user_id and not allow_env_fallback:
            logger.warning("[Antigravity] No OAuth/API token available (env fallback disabled).")

        # Project ID resolution (config → user env → system env)
        if not self._project_id:
            project_keys = (
                "ANTIGRAVITY_PROJECT_ID",
                "GOOGLE_CLOUD_PROJECT",
                "GCLOUD_PROJECT",
                "GCP_PROJECT",
                "CLOUDSDK_CORE_PROJECT",
                "PROJECT_ID",
            )
            for cfg in (self.config, nested_cfg):
                if isinstance(cfg, dict):
                    for key in ("project_id", "antigravity_project_id", "quota_project", "x_goog_user_project"):
                        val = cfg.get(key)
                        if val:
                            self._project_id = str(val)
                            break
                if self._project_id:
                    break
            if not self._project_id and db and user_id:
                try:
                    from kait_os_main.core.runtime.service_ports import get_user_env_service

                    env_service = get_user_env_service()
                    for key in project_keys:
                        val = await env_service.get_env(db, user_id, key)
                        if val:
                            self._project_id = str(val)
                            break
                except Exception as e:
                    logger.debug(f"[Antigravity] User env project lookup failed: {e}")
            if not self._project_id:
                for key in project_keys:
                    val = os.getenv(key)
                    if val:
                        self._project_id = str(val)
                        break

        if self._token and token_source:
            logger.info(
                "[Antigravity] Using token source=%s, token_id=%s",
                token_source,
                fingerprint_secret(self._token, namespace="antigravity_auth_token"),
            )
            # Heuristic warning: API keys (AIza...) are not valid OAuth access tokens for Antigravity
            if self._token.startswith("AIza") or len(self._token) == 39:
                logger.warning("[Antigravity] Detected Google API key format. Antigravity requires OAuth access token.")

        # 0. 설정 추출 (Cache Check 전에 필요)
        nested_cfg = self.config.get("config") or {}
        gateway_mode = (self.config.get("gateway_mode") or nested_cfg.get("gateway_mode") or os.getenv("ANTIGRAVITY_GATEWAY") or "auto").lower()

        # 1.5 Cache Check
        # self._base_url이 없거나 유효하지 않을 때만 캐시를 확인합니다.
        cache_key = f"{self._token}_{gateway_mode}"
        cache = getattr(self.__class__, "_AUTH_CACHE", {})
        if not self._base_url and cache_key in cache:
            cached = cache[cache_key]
            self._base_url = cached["base_url"]
            self._project_id = cached["project_id"]
            logger.info(f"[Antigravity] Using cached auth for {self._base_url} (project: {self._project_id})")
            return

        if not self._project_id:
            logger.warning("[Antigravity] Project ID not resolved; quota header will be missing (may cause 403).")
        if not self._project_id:
            self._project_id = os.getenv("ANTIGRAVITY_PROJECT_ID")

        # 2. 베이스 URL 결정 및 프로젝트 ID JIT 조회
        search_list = self._candidate_base_urls()

        # Default fallback if Nothing is found yet
        if not self._base_url:
            self._base_url = search_list[0] if search_list else self.BASE_URLS[0]


        for base in search_list:
            base = self._normalize_base_url(base)
            if not base:
                continue

            # 프로젝트 ID 탐색
            project = self._project_id
            if self._token and not project:
                # 🚀 JIT Resolution with 2s timeout for slowness prevention
                try:
                    project = await asyncio.wait_for(self._fetch_project_id_jit(base), timeout=2.0)
                except asyncio.TimeoutError:
                    logger.debug(f"[Antigravity] JIT resolution timed out for {base}")
                    project = None

            # 성공하거나 토큰이 있으면 이 베이스 확정
            if project or self._token:
                self._base_url = base
                self._project_id = project or self._generate_synthetic_project_id()
                logger.info(f"[Antigravity] Selected endpoint: {self._base_url} (project: {self._project_id})")

                # Cache successful resolution
                if not hasattr(self.__class__, "_AUTH_CACHE"):
                    self.__class__._AUTH_CACHE = {}
                self.__class__._AUTH_CACHE[cache_key] = {
                    "base_url": self._base_url,
                    "project_id": self._project_id,
                }
                break




        if not self._project_id:
            self._project_id = self.DEFAULT_PROJECT_ID

    def _generate_synthetic_project_id(self) -> str:
        """
        Generates a semi-stable synthetic project ID based on the token.
        Always returns a valid format for Antigravity.
        """
        import hashlib
        if not self._token:
            return self.DEFAULT_PROJECT_ID

        # Token-based seed for stability within a session
        seed = hashlib.md5(self._token.encode(), usedforsecurity=False).hexdigest()[:8]
        adjectives = ["useful", "bright", "swift", "calm", "bold", "rising", "clear", "smart"]
        nouns = ["fuze", "wave", "spark", "flow", "core", "fact", "base", "gate"]

        # Use seed to pick stable components
        seed_int = int(seed, 16)
        adj = adjectives[seed_int % len(adjectives)]
        noun = nouns[(seed_int // len(adjectives)) % len(nouns)]

        return f"{adj}-{noun}-{seed[:5]}"

    def _get_effective_model(self) -> str:
        """Resolves the model name to Antigravity-specific ID if needed."""
        model = self.model
        if model in self.MODEL_ALIASES:
            effective = self.MODEL_ALIASES[model]
            logger.debug(f"[Antigravity] Model alias applied: {model} -> {effective}")
            return effective

        # Ensure -low suffix for Gemini 3/3.1 Pro if missing (Opencode Spec)
        lower_model = model.lower()
        if (
            ("gemini-3-pro" in lower_model or "gemini-3.1-pro" in lower_model)
            and not any(t in lower_model for t in ("-low", "-high"))
        ):
            return f"{model}-low"

        return model


    def _normalize_base_url(self, base: str | None) -> str | None:
        if not base or not isinstance(base, str) or "://" not in base:
            return None
        base = base.rstrip("/")
        # 슬래시 이후 버전 조각 제거 (v1/v1beta 등)
        for v_tag in ["/v1", "/v1beta", "/v1beta1", "/v1internal"]:
            if base.endswith(v_tag):
                base = base[:-len(v_tag)]
                break
        return base

    def _candidate_base_urls(self) -> list[str]:
        nested_cfg = self.config.get("config") or {}
        existing_base = self.config.get("base_url") or nested_cfg.get("base_url") or os.getenv("ANTIGRAVITY_API_BASE")
        # Gateway preference (cloudcode vs cloudaicompanion)
        gateway_mode = (self.config.get("gateway_mode") or nested_cfg.get("gateway_mode") or os.getenv("ANTIGRAVITY_GATEWAY") or "auto").lower()
        allow_public_fallback = (
            self.config.get("allow_public_fallback")
            if self.config.get("allow_public_fallback") is not None
            else nested_cfg.get("allow_public_fallback")
        )
        if allow_public_fallback is None:
            allow_public_fallback = coerce_bool_value(
                os.getenv("ANTIGRAVITY_ALLOW_PUBLIC_FALLBACK", ""),
                default=False,
            )
        allow_sandbox = (
            self.config.get("allow_sandbox_endpoints")
            if self.config.get("allow_sandbox_endpoints") is not None
            else nested_cfg.get("allow_sandbox_endpoints")
        )
        if allow_sandbox is None:
            allow_sandbox = coerce_bool_value(
                os.getenv("ANTIGRAVITY_ALLOW_SANDBOX", ""),
                default=False,
            )

        base_list = ["https://cloudcode-pa.googleapis.com"]
        if allow_sandbox:
            base_list.extend(
                [
                    "https://daily-cloudcode-pa.sandbox.googleapis.com",
                    "https://autopush-cloudcode-pa.sandbox.googleapis.com",
                ]
            )
        if gateway_mode in ("cloudaicompanion", "companion"):
            # Only cloudaicompanion endpoints when explicitly requested
            base_list = ["https://cloudaicompanion.googleapis.com", "https://cloudaicompanion-pa.googleapis.com"]
        elif gateway_mode in ("cloudcode", "cloudcode-pa", "cloudcode_pa"):
            # Only cloudcode endpoints when explicitly requested
            base_list = ["https://cloudcode-pa.googleapis.com"]
            if allow_sandbox:
                base_list.append("https://daily-cloudcode-pa.sandbox.googleapis.com")

        bases = []
        candidates = [existing_base, self._base_url, *base_list]
        if gateway_mode in ("cloudaicompanion", "companion"):
            candidates = [b for b in candidates if isinstance(b, str) and "cloudaicompanion" in b]
        elif gateway_mode in ("cloudcode", "cloudcode-pa", "cloudcode_pa"):
            candidates = [b for b in candidates if isinstance(b, str) and "cloudcode" in b]
        elif gateway_mode == "auto" and not allow_public_fallback:
            candidates = [b for b in candidates if isinstance(b, str) and "cloudcode" in b]

        for base in candidates:
            base = self._normalize_base_url(base)
            if base and base not in bases:
                bases.append(base)
        return bases

    def _action_paths_for_base(self, base_url: str, stream: bool) -> list[str]:
        """
        Return the official action paths with fallbacks for resilience.
        """
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        return [f"/v1internal:{action}", f"/v1:{action}"]


    async def _fetch_project_id_jit(self, base_url: str) -> str | None:
        import httpx
        if not base_url or "://" not in base_url:
            return None
        url = f"{base_url}/v1internal:loadCodeAssist"
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.post(url, headers=self._get_code_assist_headers(), json={
                    "metadata": {"ideType": "IDE_UNSPECIFIED"}
                }, timeout=5.0)
                if resp.is_success:
                    pj = resp.json().get("cloudaicompanionProject")
                    return pj.get("id") if isinstance(pj, dict) else pj
        except asyncio.CancelledError:
            # Preserve timeout/cancellation semantics from outer wait_for wrappers.
            raise
        except Exception as exc:
            logger.debug("[Antigravity] JIT project lookup failed for %s: %s", base_url, exc)
        return None

    def _resolve_user_agent(self) -> str:
        config = self.config if isinstance(self.config, dict) else {}
        nested_cfg = config.get("config") if isinstance(config.get("config"), dict) else {}
        for key in ("antigravity_user_agent", "user_agent"):
            value = config.get(key) or nested_cfg.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        env_value = os.getenv("ANTIGRAVITY_USER_AGENT")
        if env_value and env_value.strip():
            return env_value.strip()
        return _ANTIGRAVITY_DEFAULT_USER_AGENT

    def _get_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": self._resolve_user_agent(),
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        # NOTE: Removed x-goog-user-project/x-goog-quota-project as they are not in the Antigravity spec
        # and may cause 403 scope errors with certain OAuth tokens.

        # Add interleaved thinking header for Claude models
        real_model = self.model
        if "claude" in real_model.lower() and "thinking" in real_model.lower():
            # Interleaved thinking beta header (May 2025 version)
            headers["anthropic-beta"] = "interleaved-thinking-2025-05-14"

        return headers

    def _get_code_assist_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": _ANTIGRAVITY_CODE_ASSIST_USER_AGENT,
            "X-Goog-Api-Client": _ANTIGRAVITY_CODE_ASSIST_API_CLIENT,
            "Client-Metadata": _ANTIGRAVITY_CODE_ASSIST_CLIENT_METADATA,
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    @staticmethod
    def _tool_call_signature(name: str, args: Any) -> str:
        try:
            normalized = safe_json_dumps(args or {}, ensure_ascii=False, sort_keys=True)
        except Exception:
            normalized = "{}"
        return f"{name}:{normalized}"

    @staticmethod
    def _build_function_call_part(
        *,
        name: str,
        args: dict[str, Any],
        call_id: str | None = None,
        thought_signature: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name, "args": args or {}}
        if isinstance(call_id, str) and call_id.strip():
            payload["id"] = call_id.strip()
        part: dict[str, Any] = {"functionCall": payload}
        if isinstance(thought_signature, str) and thought_signature.strip():
            part["thoughtSignature"] = thought_signature.strip()
        return part

    @classmethod
    def _append_gemini_transport_content_parts(
        cls,
        *,
        parts: list[dict[str, Any]],
        content: Any,
        default_signature: str | None = None,
    ) -> tuple[set[str], set[str]]:
        embedded_tool_ids: set[str] = set()
        embedded_tool_signatures: set[str] = set()

        if isinstance(content, str):
            if content.strip():
                parts.append({"text": content})
            return embedded_tool_ids, embedded_tool_signatures

        if not isinstance(content, list):
            return embedded_tool_ids, embedded_tool_signatures

        for item in content:
            part_type = cls._get_attr_or_item(item, "type")
            if part_type == "text":
                text = cls._get_attr_or_item(item, "text", "")
                if text:
                    parts.append({"text": text})
                continue

            if part_type == "tool_use":
                tool_name = cls._get_attr_or_item(item, "name", "") or ""
                if not isinstance(tool_name, str) or not tool_name.strip():
                    continue
                tool_input = cls._get_attr_or_item(item, "input")
                if tool_input is None:
                    tool_input = cls._get_attr_or_item(item, "args")
                if not isinstance(tool_input, dict):
                    tool_input = {}
                tool_id = cls._get_attr_or_item(item, "id") or cls._get_attr_or_item(item, "tool_use_id")
                normalized_id = str(tool_id).strip() if isinstance(tool_id, str) and tool_id.strip() else None
                if normalized_id:
                    embedded_tool_ids.add(normalized_id)
                embedded_tool_signatures.add(cls._tool_call_signature(tool_name, tool_input))
                thought_signature = (
                    cls._get_attr_or_item(item, "thought_signature")
                    or cls._get_attr_or_item(item, "thoughtSignature")
                    or default_signature
                )
                parts.append(
                    cls._build_function_call_part(
                        name=tool_name,
                        args=tool_input,
                        call_id=normalized_id,
                        thought_signature=thought_signature,
                    )
                )
                continue

            if part_type in ("image_url", "image", "audio", "video", "file"):
                mime_type = cls._get_attr_or_item(item, "mime_type")
                base64_data = cls._get_attr_or_item(item, "data")

                if not base64_data and part_type == "image_url":
                    url_val = cls._get_attr_or_item(item, "image_url")
                    url_str = url_val.get("url", "") if isinstance(url_val, dict) else (url_val or "")
                    parsed_mime_type, parsed_base64_data = parse_base64_data_url(url_str)
                    if parsed_mime_type and parsed_base64_data:
                        mime_type = parsed_mime_type
                        base64_data = parsed_base64_data

                if base64_data and mime_type:
                    parts.append(
                        {
                            "inlineData": {
                                "mimeType": mime_type,
                                "data": base64_data,
                            }
                        }
                    )
                elif part_type == "image_url":
                    url_val = cls._get_attr_or_item(item, "image_url")
                    url_str = url_val.get("url", "") if isinstance(url_val, dict) else (url_val or "")
                    if url_str:
                        parts.append({"text": f"[Image: {url_str}]"})

        return embedded_tool_ids, embedded_tool_signatures

    def _resolve_max_tokens(self, model_name: str | None = None) -> int:
        """Return the shared explicit-first, model-aware output budget."""
        nested_cfg = self.config.get("config") or {}
        try:
            manifest = self.manifest
        except AttributeError:
            manifest = None
        return resolve_adaptive_output_budget(
            explicit_values=(
                self.config.get("max_tokens"),
                self.config.get("output_token_limit"),
                self.config.get("max_output_tokens"),
                nested_cfg.get("max_tokens"),
                nested_cfg.get("output_token_limit"),
                nested_cfg.get("max_output_tokens"),
                os.getenv("EXECUTOR_MAX_OUTPUT_TOKENS"),
            ),
            model_max_output=resolve_manifest_model_max_output(
                manifest,
                model_name or self.model,
            ),
        )

    def _prepare_payload(self, messages: list[Any]) -> dict[str, Any]:
        real_model = self._get_effective_model()

        contents = []
        system_instructions: list[dict[str, Any]] = []
        signature = self._get_thought_signature()

        non_system_messages = []
        for m in messages:
            role = self._get_attr_or_item(m, "role", "user")
            content = self._get_attr_or_item(m, "content", "")
            if role == "system":
                if content:
                    system_text = ""
                    if isinstance(content, str):
                        system_text = content
                    elif isinstance(content, list):
                        text_chunks = [
                            part.get("text", "")
                            for part in content
                            if isinstance(part, dict) and isinstance(part.get("text"), str)
                        ]
                        system_text = "\n".join(chunk for chunk in text_chunks if chunk).strip()
                    elif isinstance(content, dict) and isinstance(content.get("text"), str):
                        system_text = content.get("text", "")
                    else:
                        raise ValueError(
                            f"Unsupported system message content type: {type(content).__name__}. "
                            "Automatic string serialization is disabled."
                        )
                    if system_text:
                        system_instructions.append({"text": system_text})
                continue
            non_system_messages.append(m)

        # Manual builder only (deprecated)
        processed_messages = []
        for m in non_system_messages:
            role = self._get_attr_or_item(m, "role", "user")
            content = self._get_attr_or_item(m, "content", "")

            # Prepare parts - skip text content if it's a tool response message (it goes into functionResponse)
            parts = []
            is_tool_response = (role == "tool" or self._get_attr_or_item(m, "tool_call_id"))
            embedded_tool_ids: set[str] = set()
            embedded_tool_signatures: set[str] = set()

            if not is_tool_response:
                embedded_tool_ids, embedded_tool_signatures = self._append_gemini_transport_content_parts(
                    parts=parts,
                    content=content,
                    default_signature=signature,
                )

            # Handle Tool Calls (Assistant Message)
            tool_calls = self._get_attr_or_item(m, "tool_calls")
            if tool_calls:
                for tc in tool_calls:
                    normalized = self._normalize_tool_call(tc)
                    if not normalized:
                        continue
                    normalized_id = normalized.get("id")
                    if isinstance(normalized_id, str) and normalized_id.strip() in embedded_tool_ids:
                        continue
                    if self._tool_call_signature(
                        normalized.get("name", ""),
                        normalized.get("args", {}) or {},
                    ) in embedded_tool_signatures:
                        continue
                    parts.append(
                        self._build_function_call_part(
                            name=normalized.get("name", ""),
                            args=normalized.get("args", {}) or {},
                            call_id=normalized_id,
                            thought_signature=signature,
                        )
                    )

            # Handle Tool Result (Tool Message)
            tool_call_id = self._get_attr_or_item(m, "tool_call_id")
            if role == "tool" or tool_call_id:
                response_payload = {"result": self._normalize_tool_response_payload(content)}

                parts.append(
                    {
                        "functionResponse": {
                            "name": self._get_attr_or_item(m, "name", "")
                            or self._get_attr_or_item(m, "tool_name", "")
                            or "tool",
                            "response": response_payload,
                            **({"id": tool_call_id} if tool_call_id else {}),
                        }
                    }
                )
                gemini_role = "user"
            else:
                gemini_role = "model" if role in ["assistant", "model"] else "user"

            if parts:
                processed_messages.append({"role": gemini_role, "parts": parts})

        # Strict contract: preserve original message boundaries (no same-role merge).
        contents = processed_messages

        nested_cfg = self.config.get("config") or {}
        gen_cfg = {
            "temperature": self.config.get("temperature", nested_cfg.get("temperature", 0.7)),
            "maxOutputTokens": self._resolve_max_tokens(real_model),
        }

        # Thinking config (Gemini/Claude)
        reasoning_config = self.config.get("reasoning") or nested_cfg.get("reasoning") or {}
        if not isinstance(reasoning_config, dict):
            reasoning_config = {}

        reasoning_effort = (
            self.config.get("reasoning_effort")
            or nested_cfg.get("reasoning_effort")
            or reasoning_config.get("effort")
        )
        raw_show_reasoning = self.config.get("show_reasoning", nested_cfg.get("show_reasoning"))
        if raw_show_reasoning is None:
            raw_show_reasoning = reasoning_config.get("show_reasoning")
        show_reasoning_explicit = raw_show_reasoning if isinstance(raw_show_reasoning, bool) else None
        thinking_budget = self.config.get("thinking_budget")
        if thinking_budget is None:
            thinking_budget = nested_cfg.get("thinking_budget")

        model_lower = (real_model or "").lower()
        is_gemini3 = "gemini-3" in model_lower
        is_gemini25 = "gemini-2.5" in model_lower
        supports_thinking = self.supports_capability("thinking")
        known_model_capabilities = self._model_supports is not None
        inferred_thinking_capable = supports_thinking or (
            not known_model_capabilities and (is_gemini3 or is_gemini25 or "thinking" in model_lower)
        )
        show_reasoning = (
            show_reasoning_explicit
            if show_reasoning_explicit is not None
            else inferred_thinking_capable
        )

        # show_reasoning은 UI 이벤트 가시성 토글이 아니라 thinking 비용 토글이다.
        if reasoning_effort is None:
            if show_reasoning is False and inferred_thinking_capable:
                reasoning_effort = "none"
            elif show_reasoning is True and inferred_thinking_capable:
                reasoning_effort = "auto"

        normalized_effort = (
            normalize_thinking_effort(reasoning_effort, default="auto")
            if reasoning_effort is not None
            else None
        )

        if known_model_capabilities and not supports_thinking:
            if normalized_effort is not None or thinking_budget is not None:
                logger.warning(
                    "[Antigravity] Model '%s' does not support thinking; ignoring reasoning config",
                    real_model,
                )
        else:
            # Gemini 3 uses thinkingLevel strings; Gemini 2.5 uses thinkingBudget.
            if is_gemini3 and normalized_effort:
                if normalized_effort in {"auto", "none"}:
                    budget = -1 if normalized_effort == "auto" else 0
                    gen_cfg["thinkingConfig"] = {
                        "thinkingBudget": budget,
                        "includeThoughts": bool(show_reasoning),
                    }
                else:
                    supported_levels = ("minimal", "low", "medium", "high") if "flash" in model_lower else ("low", "high")
                    level = clamp_level_to_supported(normalized_effort, supported_levels)
                    gen_cfg["thinkingConfig"] = {
                        "thinkingLevel": level,
                        "includeThoughts": bool(show_reasoning),
                    }
            elif is_gemini25 or thinking_budget is not None or "thinking" in model_lower or normalized_effort:
                if isinstance(thinking_budget, int):
                    budget = thinking_budget
                elif normalized_effort:
                    budget = resolve_budget_from_effort(
                        normalized_effort,
                        min_budget=0,
                        max_budget=32768,
                        dynamic_allowed=True,
                        zero_allowed=True,
                        default_effort="medium",
                    )
                else:
                    budget = 8192
                if "gemini-2.5-flash" in model_lower and budget > 24576:
                    budget = 24576
                gen_cfg["thinkingConfig"] = {
                    "thinkingBudget": budget,
                    "includeThoughts": bool(show_reasoning),
                }
                if isinstance(budget, int) and budget > 0 and gen_cfg.get("maxOutputTokens") is not None:
                    if gen_cfg["maxOutputTokens"] <= budget:
                        gen_cfg["maxOutputTokens"] = budget + 2048


        request_body = {
            "contents": contents,
            "generationConfig": gen_cfg,
        }

        # Identity and Tool Hardening (Opencode Antigravity Spec)
        identity_prompt = self.ANTIGRAVITY_SYSTEM_INSTRUCTION
        is_claude = "claude" in real_model.lower()
        if is_claude and self.tools:
            identity_prompt += "\n\n" + self.CLAUDE_TOOL_SYSTEM_INSTRUCTION

        # Combine all system instruction parts into one text block for maximum compatibility
        system_text = identity_prompt
        if system_instructions:
            for s in system_instructions:
                if isinstance(s, dict) and s.get("text"):
                    system_text += "\n\n" + s["text"]

        request_body["systemInstruction"] = {
            "role": "user",
            "parts": [{"text": system_text}]
        }

        if self.tools:
            tool_defs = [self._convert_utcp_to_native(t) for t in self.tools]
            request_body["tools"] = [{"functionDeclarations": tool_defs}]

        # Add session ID if present (stable key for signature caching)
        session_id = self.config.get("session_id")
        if session_id:
            request_body["sessionId"] = str(session_id)

        return request_body

    def _get_thought_signature(self) -> str | None:
        model_lower = (self.model or "").lower()
        if "thinking" in model_lower or "gemini-3" in model_lower:
            return "skip_thought_signature_validator"
        return None

    def _normalize_tool_response_payload(self, content: Any) -> Any:
        if content is None:
            return ""
        if isinstance(content, (str, dict, list, int, float, bool)):
            return content
        if isinstance(content, (bytes, bytearray, memoryview)):
            return bytes(content).decode("utf-8", errors="replace")
        raise ValueError(
            f"Unsupported Antigravity tool response payload type: {type(content).__name__}. "
            "Automatic string serialization is disabled."
        )

    def _summarize_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        contents = payload.get("contents", [])
        summary = []
        for entry in contents if isinstance(contents, list) else []:
            role = entry.get("role") if isinstance(entry, dict) else None
            parts_summary = []
            for part in entry.get("parts", []) if isinstance(entry, dict) else []:
                if not isinstance(part, dict):
                    parts_summary.append({"type": "raw"})
                    continue
                if "text" in part:
                    parts_summary.append({"text_len": len(part.get("text") or "")})
                elif "functionCall" in part:
                    fc = part.get("functionCall", {}) if isinstance(part.get("functionCall"), dict) else {}
                    parts_summary.append(
                        {"functionCall": {"name": fc.get("name"), "arg_keys": list((fc.get("args") or {}).keys())}}
                    )
                elif "functionResponse" in part:
                    fr = part.get("functionResponse", {}) if isinstance(part.get("functionResponse"), dict) else {}
                    resp = fr.get("response") if isinstance(fr.get("response"), dict) else {}
                    parts_summary.append(
                        {"functionResponse": {"name": fr.get("name"), "response_keys": list(resp.keys())}}
                    )
                elif "inlineData" in part:
                    idata = part.get("inlineData", {}) if isinstance(part.get("inlineData"), dict) else {}
                    parts_summary.append({"inlineData": {"mimeType": idata.get("mimeType")}})
                else:
                    parts_summary.append({"keys": list(part.keys())})
            summary.append({"role": role, "parts": parts_summary})
        return {
            "has_tools": bool(payload.get("tools")),
            "contents": summary,
        }

    def _payload_variants(self, request_body: dict[str, Any], real_model: str, *, base_url: str) -> list[dict[str, Any]]:
        """
        Return official Antigravity wrapped payload + Gemini flat fallback.
        (Fact based on Opencode Spec line 1320+)
        """
        # Resolve project ID: fixed -> env -> synthetic
        project_id = self._project_id or self.config.get("project_id")
        if not project_id:
            project_id = os.getenv("ANTIGRAVITY_PROJECT_ID") or self._generate_synthetic_project_id()

        wrapped = {
            "project": str(project_id),
            "model": real_model,
            "request": request_body,
            "requestType": "agent",
            "userAgent": "antigravity",
            "requestId": f"agent-{uuid.uuid4()}"
        }

        # We prefer the wrapped version for Antigravity gateways,
        # but keep flat fallback for Gemini models as Daily sandbox can be picky (Truth in Code).
        if "cloudcode" in (base_url or "") or "antigravity" in (base_url or ""):
            return [wrapped, request_body]

        return [request_body]

    async def ainvoke(self, messages: list[Any]) -> Any:
        import httpx
        await self._resolve_auth()
        payload = self._prepare_payload(messages)
        headers = self._get_headers()
        force_retry_auth = False
        last_error = None
        effective_model = self._get_effective_model()
        # We start with the primary truth (daily-cloudcode or current _base_url)
        base_candidates = self._candidate_base_urls()

        async with httpx.AsyncClient() as client:
            for base in base_candidates:
                actions = self._action_paths_for_base(base, stream=False)
                for action in actions:
                    url = f"{base}{action}"
                    for variant in self._payload_variants(payload, effective_model, base_url=base):
                        while True:
                            try:
                                resp = await client.post(url, headers=headers, json=variant, timeout=120.0)
                                if resp.status_code in (401, 403) and not force_retry_auth:
                                    logger.warning(f"[Antigravity] Auth failure ({resp.status_code}). Retrying once.")
                                    await self._resolve_auth(force=True)
                                    headers = self._get_headers()
                                    force_retry_auth = True
                                    continue

                                if not resp.is_success:
                                    # If 404 or 400, this variant/endpoint is likely wrong. Continue to next.
                                    payload_summary = self._summarize_payload(payload)
                                    logger.error(
                                        "[Antigravity] Request error %s at %s (variant=%s). body=%s summary=%s",
                                        resp.status_code,
                                        url,
                                        "wrapped" if "request" in variant else "flat",
                                        (resp.text or "")[:2000],
                                        payload_summary,
                                    )
                                    last_error = Exception(f"Antigravity Error {resp.status_code} at {url}: {resp.text}")
                                    break

                                self._base_url = base
                                return self._format_response(resp.json().get("response", resp.json()))
                            except Exception as e:
                                last_error = e
                                break
        raise last_error or Exception(f"Could not reach Antigravity at {self._base_url}")

    async def astream(self, messages: list[Any]) -> AsyncGenerator[Any, None]:
        import httpx
        await self._resolve_auth()

        payload = self._prepare_payload(messages)
        headers = self._get_headers()
        headers["Accept"] = "text/event-stream"

        last_error: Exception | None = None
        force_retry_auth = False
        effective_model = self._get_effective_model()
        base_candidates = self._candidate_base_urls()
        emitted_payload_count = 0
        terminal_observed = False

        async with httpx.AsyncClient() as client:
            for base in base_candidates:
                actions = self._action_paths_for_base(base, stream=True)
                for action in actions:
                    url = f"{base}{action}"
                    for variant in self._payload_variants(payload, effective_model, base_url=base):
                        while True:
                            try:
                                async with client.stream("POST", url, headers=headers, json=variant, timeout=180.0) as stream:
                                    if stream.status_code in (401, 403) and not force_retry_auth:
                                        logger.warning(f"[Antigravity] Auth failure ({stream.status_code}). Retrying once.")
                                        await self._resolve_auth(force=True)
                                        headers = self._get_headers()
                                        headers["Accept"] = "text/event-stream"
                                        force_retry_auth = True
                                        await stream.aread()
                                        continue

                                    if stream.status_code != 200:
                                        err_text = await stream.aread()
                                        err_body = err_text.decode("utf-8", errors="replace")
                                        payload_summary = self._summarize_payload(payload)
                                        logger.error(
                                            "[Antigravity] Stream error %s at %s (variant=%s). body=%s summary=%s",
                                            stream.status_code,
                                            url,
                                            "wrapped" if "request" in variant else "flat",
                                            err_body[:2000],
                                            payload_summary,
                                        )
                                        # Only record as error if we don't succeed later
                                        last_error = Exception(f"Antigravity Stream Error {stream.status_code} at {url}: {err_body}")
                                        break

                                    self._base_url = base
                                    data_buffer: list[str] = []
                                    pending_metadata: list[dict[str, Any]] = []
                                    done_observed = False
                                    async for line in stream.aiter_lines():
                                        if not line:
                                            if not data_buffer:
                                                continue
                                            chunk_raw = "\n".join(data_buffer).strip()
                                            data_buffer.clear()
                                            if chunk_raw == "[DONE]":
                                                done_observed = True
                                                terminal_observed = True
                                                break
                                            chunk_data = json.loads(chunk_raw)
                                            async for event in self._iter_stream_events(chunk_data):
                                                if self._is_terminal_metadata_event(event):
                                                    terminal_observed = True
                                                if self._is_substantive_stream_event(event):
                                                    emitted_payload_count += 1
                                                    for buffered_event in pending_metadata:
                                                        yield buffered_event
                                                    pending_metadata.clear()
                                                    yield event
                                                elif emitted_payload_count > 0 or terminal_observed:
                                                    yield event
                                                else:
                                                    pending_metadata.append(event)
                                            continue

                                        if line.startswith("data:"):
                                            data_buffer.append(line[5:].lstrip())

                                    if not done_observed and data_buffer:
                                        chunk_raw = "\n".join(data_buffer).strip()
                                        data_buffer.clear()
                                        if chunk_raw == "[DONE]":
                                            terminal_observed = True
                                        elif chunk_raw:
                                            chunk_data = json.loads(chunk_raw)
                                            async for event in self._iter_stream_events(chunk_data):
                                                if self._is_terminal_metadata_event(event):
                                                    terminal_observed = True
                                                if self._is_substantive_stream_event(event):
                                                    emitted_payload_count += 1
                                                    for buffered_event in pending_metadata:
                                                        yield buffered_event
                                                    pending_metadata.clear()
                                                    yield event
                                                elif emitted_payload_count > 0 or terminal_observed:
                                                    yield event
                                                else:
                                                    pending_metadata.append(event)

                                    if terminal_observed:
                                        for buffered_event in pending_metadata:
                                            yield buffered_event
                                        return

                                    last_error = RuntimeError(
                                        "Antigravity stream closed before a terminal finish event"
                                    )
                                    if emitted_payload_count > 0:
                                        yield self._build_stream_error_event(
                                            last_error,
                                            emitted_payload_count=emitted_payload_count,
                                        )
                                        return
                                    break
                            except Exception as e:
                                last_error = e
                                if terminal_observed:
                                    return
                                if emitted_payload_count > 0:
                                    yield self._build_stream_error_event(
                                        e,
                                        emitted_payload_count=emitted_payload_count,
                                    )
                                    return
                                break

        raise last_error or Exception(f"Could not reach Antigravity streaming at {self._base_url}")

    @staticmethod
    def _is_substantive_stream_event(event: Any) -> bool:
        if not isinstance(event, dict):
            return True
        event_type = str(event.get("type") or "").strip().lower()
        if event_type in {"usage_metadata", "response_metadata"}:
            return False
        if event_type in {"content", "thinking"}:
            return bool(event.get("content"))
        return True

    @staticmethod
    def _is_terminal_metadata_event(event: Any) -> bool:
        return (
            isinstance(event, dict)
            and event.get("type") == "response_metadata"
            and bool(event.get("finish_reason"))
        )

    @staticmethod
    def _build_stream_error_event(
        error: Exception,
        *,
        emitted_payload_count: int,
    ) -> dict[str, Any]:
        return {
            "type": "stream_error",
            "error": str(error),
            "partial_output_preserved": emitted_payload_count > 0,
            "chunks_received": emitted_payload_count,
            "emitted_payload_count": emitted_payload_count,
            "response_status": "incomplete",
            "stream_cutoff_kind": "provider_stream_ended_before_terminal",
        }
    def _format_response(self, data: dict) -> Any:
        return _AntigravityMockResponse(data)

    def _format_chunk(self, data: dict) -> Any:
        return _AntigravityMockEvent(data)

    @staticmethod
    def _normalize_tool_call(tool_call: Any) -> dict[str, Any] | None:
        """Normalize tool call shapes into {name, args, id} for Antigravity."""
        if tool_call is None:
            return None

        # Dict-style tool call (OpenAI or internal)
        if isinstance(tool_call, dict):
            # OpenAI: {"id","type","function":{"name","arguments"}}
            func = tool_call.get("function")
            if isinstance(func, dict):
                name = func.get("name") or tool_call.get("name")
                args = func.get("arguments")
            else:
                name = tool_call.get("name") or tool_call.get("tool_name")
                args = tool_call.get("args") or tool_call.get("tool_args") or tool_call.get("arguments")

            call_id = tool_call.get("id") or tool_call.get("tool_call_id")

            # Parse JSON args string if needed
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {"_raw": args}

            if not name:
                return None

            return {"name": name, "args": args or {}, "id": call_id or f"call_{uuid.uuid4().hex}"}

        # Object-style tool call
        name = getattr(tool_call, "name", None)
        args = getattr(tool_call, "args", None)
        call_id = getattr(tool_call, "id", None)

        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {"_raw": args}

        if not name:
            return None

        return {"name": name, "args": args or {}, "id": call_id or f"call_{uuid.uuid4().hex}"}

    async def _iter_stream_events(self, chunk_data: dict[str, Any]) -> AsyncGenerator[dict[str, Any], None]:
        """
        Convert Antigravity SSE JSON chunks into KAIT streaming events.
        Expected format (per spec): {"response": {"candidates": [{"content": {"parts": [...]}}], ...}, ...}
        """
        if not isinstance(chunk_data, dict):
            return

        payload = chunk_data.get("response", chunk_data)
        if not isinstance(payload, dict):
            return

        usage = payload.get("usageMetadata")
        if isinstance(usage, dict) and usage:
            yield {"type": "usage_metadata", "usage": usage}

        candidates = payload.get("candidates", [])
        for cand in candidates or []:
            content = cand.get("content", {}) if isinstance(cand, dict) else {}
            parts = content.get("parts", []) if isinstance(content, dict) else []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                thought_signature = part.get("thoughtSignature") or part.get("thought_signature")
                is_thought = bool(part.get("thought")) or bool(thought_signature)
                part_type = part.get("type")
                if isinstance(part_type, str) and part_type.lower() in {"thought", "thinking"}:
                    is_thought = True
                if "text" in part:
                    text = part.get("text") or ""
                    if text:
                        if is_thought:
                            thinking_event = {"type": "thinking", "content": text}
                            if thought_signature:
                                thinking_event["thought_signature"] = thought_signature
                            yield thinking_event
                        else:
                            yield {"type": "content", "content": text}

                # Handle multimodal output (Gemini-style inlineData)
                if "inlineData" in part:
                    id_data = part.get("inlineData")
                    if isinstance(id_data, dict):
                        m_type = id_data.get("mimeType")
                        m_data = id_data.get("data")
                        if m_type and m_data:
                            prefix = "image" if m_type.startswith("image") else "file"
                            yield {
                                "type": prefix if prefix != "file" else "content",
                                "content": [{"type": "image_url", "image_url": {"url": f"data:{m_type};base64,{m_data}"}}] if prefix == "image" else f"[File: {m_type}]"
                            }

                if "functionCall" in part:
                    fc = part.get("functionCall") or {}
                    if isinstance(fc, dict):
                        tool_id = fc.get("id") or f"antigravity_{uuid.uuid4()}"
                        yield {
                            "type": "tool_call",
                            "id": tool_id,
                            "name": fc.get("name", ""),
                            "args": fc.get("args", {}) or {},
                        }

        finish_event = build_finish_reason_event(extract_google_finish_reason(payload))
        if finish_event is not None:
            yield finish_event

    def get_prompt_tools_payload(self, messages: list[Any], *, streaming: bool = True) -> Any:
        if not self.tools:
            return None
        return [{"functionDeclarations": [self._convert_utcp_to_native(tool) for tool in self.tools]}]

    def bind_tools(self, tools: list[dict[str, Any]]):
        self.tools = [self._normalize_tool_to_utcp(t) for t in tools]

    def _convert_utcp_to_native(self, tool: dict[str, Any]) -> Any:
        utcp_tool = self._normalize_tool_to_utcp(tool)
        if not utcp_tool:
            return None

        inputs = utcp_tool.get("inputs", {"type": "object", "properties": {}})
        if not isinstance(inputs, dict):
            inputs = {"type": "object", "properties": {}}
        defs = (
            (inputs or {}).get("$defs")
            or (inputs or {}).get("definitions")
            or utcp_tool.get("$defs")
            or utcp_tool.get("definitions")
            or {}
        )
        is_claude = "claude" in (self.model or "").lower()
        uppercase_types = True
        sanitized = convert_json_schema_to_gemini_schema(
            inputs,
            defs,
            uppercase_types=uppercase_types,
            keep_empty_object=is_claude,
        )
        if is_claude:
            sanitized = self._ensure_claude_object_schema(sanitized, uppercase_types=uppercase_types)
            self._inject_claude_placeholders(sanitized)

        return {
            "name": utcp_tool.get("name"),
            "description": utcp_tool.get("description"),
            "parameters": sanitized,
        }

    def _inject_claude_placeholders(self, schema: Any) -> None:
        if isinstance(schema, dict):
            schema_type = schema.get("type")
            is_upper = isinstance(schema_type, str) and schema_type.isupper()
            if schema_type in ("OBJECT", "object") and not schema.get("properties"):
                schema["properties"] = {
                    "_placeholder": {
                        "type": "BOOLEAN" if is_upper else "boolean",
                        "description": "Placeholder. Always pass true.",
                    }
                }
                schema["required"] = ["_placeholder"]
            for value in schema.values():
                self._inject_claude_placeholders(value)
        elif isinstance(schema, list):
            for item in schema:
                self._inject_claude_placeholders(item)

    def _ensure_claude_object_schema(self, schema: Any, *, uppercase_types: bool) -> dict[str, Any]:
        """Claude tool input schemas must be objects; wrap non-object schemas."""
        obj_type = "OBJECT" if uppercase_types else "object"
        if not isinstance(schema, dict):
            return {
                "type": obj_type,
                "properties": {"value": {"type": "STRING" if uppercase_types else "string"}},
                "required": ["value"],
                "description": "Wrapped non-object schema for Claude tools.",
            }
        schema_type = schema.get("type")
        if schema_type not in ("OBJECT", "object"):
            wrapped = {
                "type": obj_type,
                "properties": {"value": schema},
                "required": ["value"],
                "description": "Wrapped non-object schema for Claude tools.",
            }
            return wrapped
        return schema

    def _parse_tool_call(self, response: Any) -> dict[str, Any] | None:
        try:
            candidates = getattr(response, "candidates", [])
            if not candidates: return None
            for p in candidates[0].get("content", {}).get("parts", []):
                if "functionCall" in p:
                    fc = p["functionCall"]
                    return {"name": fc["name"], "args": fc.get("args", {}), "id": fc.get("id")}
        except Exception as e:
            logger.debug(f"[Antigravity] Tool call parsing failed: {e}")
        return None

    def _convert_messages_for_api(self, messages: list[Any]) -> Any:
        return self._prepare_payload(messages)

    async def generate_response(self, messages, config, db=None, user_id=None, **kwargs):
        return await super().generate_response(messages, config, db=db, user_id=user_id, **kwargs)

    async def stream_response(self, messages, config, db=None, user_id=None, **kwargs):
        async for chunk in super().stream_response(messages, config, db=db, user_id=user_id, **kwargs):
            yield chunk
