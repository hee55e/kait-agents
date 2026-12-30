"""
Token Counter
토큰 카운팅 유틸리티
"""

import importlib
import json
import logging
from collections import OrderedDict
from threading import Lock
from typing import Any

import tiktoken

from kait_os_main.core.common.content import extract_text
from kait_os_main.core.common.payload_sanitizer import (
    sanitize_multimodal_payload,
    sanitize_text_payload,
)
from kait_os_main.core.common.token_usage import guess_file_mime_type
from kait_os_main.core.llm_direct.token_policies import (
    normalize_media_resolution_level,
    resolve_provider_media_token_cost,
)
from kait_os_main.utils.json_utils import to_json_compatible

logger = logging.getLogger(__name__)

# Audio-understanding context rate, model-scoped on purpose.
#
# The provider publishes two different audio numbers and they are not
# interchangeable:
#
#   * context window: ~600 tokens per minute of audio  -> 10 tokens/second
#   * billing:        1,200 input tokens per minute    -> 20 tokens/second
#
# The billing figure already includes the 2x audio multiplier, so using it for
# prompt-budget estimation would overstate the context by 2x. This owns the
# CONTEXT rate only; billed tokens come from the provider's own usage report
# (``input_tokens_details``), never from a local estimate.
#
# ``TokenCounter._AUDIO_TOKENS_PER_SECOND`` (32) is Gemini's published audio
# rate. Keeping that as the global default and overriding per model family is
# what keeps Gemini accounting intact while fixing OpenAI's 3.2x overstatement.
_AUDIO_TOKENS_PER_SECOND_BY_MODEL_PREFIX: tuple[tuple[str, int], ...] = (
    ("gpt-6.3-astra", 10),
)


def _audio_tokens_per_second_for_model(model_name: str | None) -> int | None:
    """Context-window tokens per second of audio, or ``None`` when unverified."""
    normalized = (model_name or "").strip().lower()
    if not normalized:
        return None
    for prefix, rate in _AUDIO_TOKENS_PER_SECOND_BY_MODEL_PREFIX:
        if normalized == prefix or normalized.startswith(f"{prefix}-"):
            return rate
    return None


def _prewarm_tiktoken_runtime() -> None:
    try:
        importlib.import_module("regex")
    except Exception:  # pragma: no cover - tiktoken will surface/count fallback later.
        pass

    for encoding_name in ("cl100k_base", "o200k_base"):
        try:
            tiktoken.get_encoding(encoding_name)
        except Exception:
            pass


_prewarm_tiktoken_runtime()


# BPE 인코딩 결과 카운트 캐시 (프로세스 전역, bounded LRU).
#
# 재귀 턴은 매 이터레이션 같은 히스토리 텍스트를 다시 카운트한다 — 캐시가 없으면
# 이터레이션당 전체 컨텍스트를 재인코딩해 이벤트루프/스레드가 컨텍스트 크기에
# 비례해 태워진다 (2026-07-19 py-spy 실측: 가벼운 8-재귀 턴에서 2.4s).
# 키는 텍스트 해시만 보관해 원문을 붙잡지 않는다.
_COUNT_CACHE: OrderedDict[tuple[str, int, int], int] = OrderedDict()
_COUNT_CACHE_MAX_ENTRIES = 8192
_COUNT_CACHE_MIN_TEXT_LEN = 64  # 짧은 문자열은 인코딩이 캐시 관리보다 싸다.
_COUNT_CACHE_LOCK = Lock()


def _cached_encode_count(encoding: Any, text: str) -> int:
    if len(text) < _COUNT_CACHE_MIN_TEXT_LEN:
        return len(encoding.encode(text))

    key = (str(getattr(encoding, "name", "")), len(text), hash(text))
    with _COUNT_CACHE_LOCK:
        cached = _COUNT_CACHE.get(key)
        if cached is not None:
            _COUNT_CACHE.move_to_end(key)
            return cached

    count = len(encoding.encode(text))

    with _COUNT_CACHE_LOCK:
        _COUNT_CACHE[key] = count
        if len(_COUNT_CACHE) > _COUNT_CACHE_MAX_ENTRIES:
            _COUNT_CACHE.popitem(last=False)
    return count


class TokenCounter:
    """토큰 카운터"""
    _ROLE_OVERHEAD_TOKENS = 4
    _IMAGE_TOKEN_COST = 512
    _VIDEO_TOKEN_COST = 768
    _AUDIO_TOKEN_COST = 512
    _VIDEO_TOKENS_PER_SECOND = 263
    _AUDIO_TOKENS_PER_SECOND = 32
    _PDF_PAGE_TOKEN_COST = 258
    _PROMPT_CONTENT_PART_TYPES = frozenset(
        {
            "text",
            "image",
            "image_url",
            "audio",
            "audio_url",
            "video",
            "video_url",
            "file",
            "file_url",
            "inline_data",
        }
    )
    _DEFAULT_ENCODING = "cl100k_base"
    _OPENAI_HIGH_CAPACITY_ENCODING = "o200k_base"
    # tiktoken publishes no mapping for the gpt-6 family, so these IDs reach
    # _choose_fallback_encoding instead of encoding_for_model. Leaving them out
    # silently counted the whole gpt-6 line with cl100k_base (the pre-o200k
    # encoding): measured 36 vs 22 tokens for one Korean sentence, i.e. ~54%
    # overcount, which over-trimmed every prompt budget and compaction threshold
    # on our Korean-heavy sessions. Keep this list aligned with the model IDs the
    # provider manifests actually admit, not with tiktoken's release history.
    _O200K_MODEL_PREFIXES = (
        "gpt-5",
        "gpt5",
        "gpt-6",
        "gpt6",
        "o1",
        "o3",
        "o4",
        "gpt-4o",
        "chatgpt-4o",
    )
    # tiktoken publishes no mapping for any DeepSeek model either, so the whole
    # line fell back to cl100k_base. Measured against the live endpoint
    # (2026-12-21): cl100k_base overcounted Korean prose by 54% (1,541 vs
    # 1,001) while undercounting JSON and tool-definition payloads by 8-20%,
    # so no single ratio could repair it. The provider's own published
    # tokenizer (deepseek-ai/DeepSeek-V4.1-Flash, MIT) matched the reported
    # prompt_tokens exactly on prose, code, JSON and tool definitions.
    _DEEPSEEK_MODEL_PREFIXES = (
        "deepseek",
    )
    _INIT_WARNING_CACHE: set[str] = set()
    _INIT_WARNING_LOCK = Lock()

    # 모델별 토큰 제한
    TOKEN_LIMITS = {
        # OpenAI
        "gpt-3.5-turbo": 4096,
        "gpt-3.5-turbo-16k": 16384,
        "gpt-4": 8192,
        "gpt-4-32k": 32768,
        "gpt-4-turbo": 128000,
        "gpt-4o": 128000,
        "gpt-4o-mini": 128000,
        # Anthropic
        "claude-3-opus": 200000,
        "claude-3-sonnet": 200000,
        "claude-3-haiku": 200000,
        "claude-2.1": 200000,
        "claude-2": 100000,
        "claude-instant": 100000,
        # Google
        "gemini-pro": 30720,
        "gemini-1.5-pro": 1048576,
        "gemini-1.5-flash": 1048576,
        # DeepSeek
        "deepseek-chat": 32768,
        "deepseek-coder": 16384,
        # Qwen
        "qwen-turbo": 8192,
        "qwen-plus": 32768,
        "qwen-max": 8192,
        # Default
        "default": 4096,
    }

    COUNT_POLICY_VERSION = "provider-request-footprint-v6"
    # openai/codex, codex-rs/core/src/context_manager/history.rs:
    # estimate_reasoning_length -> estimate_item_token_count (ceil(bytes / 4)).
    OPAQUE_ESTIMATOR_REVISION = "a86631502d49274cb47208925c7d3dcece032029"

    def __init__(self, model: str = None, *, provider: str | None = None):
        self.model = model
        self.provider = provider.strip().lower() if provider is not None else None
        self.encoding = self._resolve_encoding(model)

    @property
    def cache_identity(self) -> tuple:
        return (type(self).__module__, type(self).__qualname__, self.COUNT_POLICY_VERSION,
                self.model, self.provider, self._count_formatter_name(), getattr(self.encoding, "name", None))

    def _uses_openai_count_projection(self) -> bool:
        # Explicit provider wins. Legacy model-only budget/snapshot consumers use
        # only the unambiguous OpenAI model family; never apply this to Claude.
        if self.provider is not None:
            return self.provider in {"openai", "openai-codex", "openai-codex-oauth"}
        model = str(self.model or "").strip().lower()
        return model.startswith(("gpt-", "chatgpt-", "o1", "o3", "o4"))

    def _message_count_projection(self, msg: Any) -> tuple[Any, Any]:
        content = msg.get("content", "") if isinstance(msg, dict) else getattr(msg, "content", "")
        calls = msg.get("tool_calls") if isinstance(msg, dict) else getattr(msg, "tool_calls", None)
        role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", None)
        formatter_name = self._count_formatter_name()
        if self.provider == "kait":
            from kait_os_main.core.llm_direct.providers.kait.provider import _text_of

            # Gateway currently transmits role/text only, despite its manifest
            # formatter label. The concrete wire owner takes precedence.
            return _text_of(content), None
        if role == "assistant" and isinstance(content, list) and self.provider == "kimi" and calls:
            # Kimi's custom wire projector owns explicit calls; unlike OpenAI it
            # does not synthesize a content-only call here. Preserve reasoning.
            content = [part for part in content
                       if not (isinstance(part, dict) and part.get("type") == "tool_use")]
        elif role == "assistant" and isinstance(content, list) and formatter_name == "openai":
            from kait_os_main.core.llm_direct.formatters.openai.formatter import OpenAIMessageFormatter

            # Same authority as Responses: explicit calls win, otherwise content
            # is the fallback. Never compare/drop calls by guessed ID equality.
            formatter = OpenAIMessageFormatter()
            calls = formatter._resolve_responses_assistant_tool_calls(
                role=role, raw_content=content, tool_calls=calls,
            )
            if self.provider == "custom":
                # Other OpenAI-shaped transports can replay opaque state or
                # restore active tool-subturn reasoning. Only Custom uses this wire.
                content = formatter.project_chat_history(content)
            else:
                content = [part for part in content
                           if not (isinstance(part, dict) and part.get("type") == "tool_use")]
        elif role == "assistant" and formatter_name == "anthropic" and calls:
            from kait_os_main.core.llm_direct.formatters.anthropic.formatter import AnthropicMessageFormatter

            formatter = AnthropicMessageFormatter()
            # Merge only the tool lane; preserve thinking/signatures/media as-is.
            parts = content if isinstance(content, list) else [{"type": "text", "text": content or ""}]
            content = formatter.format_tool_calls_for_content(formatter.format_tool_calls(calls or []), parts)
            calls = None
        elif role == "assistant" and self.provider in {"antigravity", "google-gemini-cli-oauth"} and calls:
            from kait_os_main.core.llm_direct.providers.antigravity.provider import AntigravityProvider

            # OAuth transports own a different normalizer from the SDK formatter.
            # Limit the pure helper to the tool lane (no media/assets).
            transport = AntigravityProvider
            parts = [part for part in content if isinstance(part, dict) and part.get("type") == "tool_use"] if isinstance(content, list) else []
            ids, signatures = transport._append_gemini_transport_content_parts(parts=[], content=parts)
            remaining = []
            for call in calls:
                normalized = transport._normalize_tool_call(call)
                if normalized is None:
                    remaining.append(call)
                    continue
                if (str(normalized.get("id") or "").strip() not in ids
                        and transport._tool_call_signature(normalized["name"], normalized["args"]) not in signatures):
                    remaining.append(call)
            calls = remaining
        elif role == "assistant" and formatter_name == "google" and calls:
            from kait_os_main.core.llm_direct.formatters.google.formatter import GoogleMessageFormatter

            parts = content if isinstance(content, list) else []
            embedded_ids, embedded_signatures = GoogleMessageFormatter._collect_embedded_tool_use_markers(parts)
            remaining = []
            for call in calls:
                call_id, signature = GoogleMessageFormatter._extract_tool_call_identity(call)
                if not ((call_id and call_id in embedded_ids) or signature in embedded_signatures):
                    remaining.append(call)
            calls = remaining
        return content, calls

    def _count_formatter_name(self) -> str | None:
        if self.provider is not None:
            from kait_os_main.core.llm_direct.providers.registry import get_provider_registry

            registry = get_provider_registry()
            manifest = registry.get_manifest(self.provider)
            seen: set[str] = set()
            while isinstance(manifest, dict):
                if manifest.get("formatter"):
                    return manifest["formatter"]
                base = manifest.get("base_provider")
                if not isinstance(base, str) or base in seen:
                    return None
                seen.add(base)
                manifest = registry.get_manifest(base)
            return None
        model = str(self.model or "").lower()
        if model.startswith("claude"):
            return "anthropic"
        if model.startswith("gemini"):
            return "google"
        return "openai" if self._uses_openai_count_projection() else None

    def message_token_accounting(self, msg: Any) -> dict[str, Any]:
        """Visible estimate plus the pinned Codex opaque-length heuristic.

        Opaque context occupancy remains unknown, not zero or ciphertext BPE.
        This nonzero heuristic is NOT an upper bound. Keep ordinary provider
        overflow recovery enabled. Never reuse whole-turn reasoning usage for
        each block or mutate canonical/history/provider replay bytes.
        """
        content, calls = self._message_count_projection(msg)
        opaque_items = 0
        opaque_tokens = 0
        visible_content = content
        role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", None)
        if role == "assistant" and self._uses_openai_count_projection() and isinstance(content, list):
            visible_content = []
            for part in content:
                if (isinstance(part, dict) and part.get("type") in {"thinking", "reasoning", "compaction"}
                        and isinstance(part.get("encrypted_content"), str) and part["encrypted_content"]):
                    opaque_items += 1
                    # Codex decodes approximate base64 length, subtracts 650
                    # encryption bytes, then estimates ceil(bytes / 4). Our
                    # nonempty floor avoids treating short unknown items as free.
                    encoded_bytes = len(part["encrypted_content"].encode("utf-8", errors="surrogatepass"))
                    reasoning_bytes = max(0, encoded_bytes * 3 // 4 - 650)
                    opaque_tokens += max(1, (reasoning_bytes + 3) // 4)
                    visible_content.append({key: value for key, value in part.items() if key != "encrypted_content"})
                else:
                    visible_content.append(part)
        visible = self._count_projected_message_tokens(visible_content, calls)
        # Budget/trim operates on the owning utterance, not on detachable timing
        # dividers. Transport consumes this metadata before emitting the divider.
        metadata = msg.get("metadata") if isinstance(msg, dict) else getattr(msg, "metadata", None)
        if metadata and "model_message_timing" in metadata:
            from kait_os_main.core.context.message_timestamps import message_timing_label

            timing_label = message_timing_label(role=role, metadata=metadata, tool_calls=calls)
            if timing_label is not None:
                visible += self._count_projected_message_tokens(timing_label, None)
        return {"total_tokens": visible + opaque_tokens, "estimated_visible_tokens": visible,
                "opaque_replay_items": opaque_items,
                "opaque_replay_estimated_tokens": opaque_tokens}

    def count_tool_definition_tokens(self, tools_payload: Any) -> int:
        """Count the already-selected provider tools, not a catalog/config union."""
        if tools_payload is None or tools_payload == [] or tools_payload == {}:
            return 0
        from kait_os_main.core.common.token_usage import stable_provider_json

        return self.count_tokens(stable_provider_json(tools_payload))

    def _count_projected_message_tokens(self, content: Any, calls: Any) -> int:
        total = self._ROLE_OVERHEAD_TOKENS + self.count_content_payload_tokens(content)
        if calls:
            try:
                serialized = json.dumps(self._make_json_serializable(calls), ensure_ascii=False)
                total += self.count_tokens(sanitize_text_payload(serialized))
            except Exception:
                total += 100
        return total

    @classmethod
    def _choose_fallback_encoding(cls, normalized_model: str) -> str:
        if normalized_model and any(normalized_model.startswith(prefix) for prefix in cls._O200K_MODEL_PREFIXES):
            return cls._OPENAI_HIGH_CAPACITY_ENCODING
        return cls._DEFAULT_ENCODING

    @classmethod
    def _warn_init_failure_once(
        cls,
        model: str | None,
        fallback_encoding: str,
        primary_error: Exception | None,
        fallback_error: Exception,
    ) -> None:
        model_label = (model or "default").strip() or "default"
        warn_key = f"{model_label}:{fallback_encoding}"
        with cls._INIT_WARNING_LOCK:
            if warn_key in cls._INIT_WARNING_CACHE:
                return
            cls._INIT_WARNING_CACHE.add(warn_key)

        if primary_error is None:
            logger.warning(
                "Failed to initialize tiktoken for model '%s': fallback encoding '%s' failed (%s). "
                "Using heuristic token estimate.",
                model_label,
                fallback_encoding,
                fallback_error,
            )
            return

        logger.warning(
            "Failed to initialize tiktoken for model '%s': encoding_for_model failed (%s), "
            "fallback encoding '%s' also failed (%s). Using heuristic token estimate.",
            model_label,
            primary_error,
            fallback_encoding,
            fallback_error,
        )

    @classmethod
    def _is_deepseek_model(cls, normalized_model: str) -> bool:
        return bool(normalized_model) and any(
            normalized_model.startswith(prefix) or f"/{prefix}" in normalized_model
            for prefix in cls._DEEPSEEK_MODEL_PREFIXES
        )

    @classmethod
    def _resolve_encoding(cls, model: str | None):
        normalized_model = (model or "").strip().lower()
        primary_error: Exception | None = None

        if cls._is_deepseek_model(normalized_model):
            from kait_os_main.core.llm_direct.utils.runtime.deepseek_tokenizer import (
                load_deepseek_encoding,
            )

            deepseek_encoding = load_deepseek_encoding()
            if deepseek_encoding is not None:
                return deepseek_encoding

        if normalized_model:
            try:
                return tiktoken.encoding_for_model(model)
            except Exception as exc:
                primary_error = exc

        fallback_encoding = cls._choose_fallback_encoding(normalized_model)
        try:
            return tiktoken.get_encoding(fallback_encoding)
        except Exception as fallback_exc:
            cls._warn_init_failure_once(model, fallback_encoding, primary_error, fallback_exc)
            return None

    def count_tokens(self, text: str | list[dict[str, Any]]) -> int:
        """텍스트(또는 UCF)의 토큰 수 계산"""
        # UCF 지원: 리스트나 딕셔너리라면 텍스트만 추출
        if isinstance(text, (list, dict)):
            text = extract_text(text)

        if not text:
            return 0

        if self.encoding:
            try:
                return _cached_encode_count(self.encoding, text)
            except Exception as e:
                logger.warning(f"Failed to count tokens with tiktoken: {e}")

        # Fallback: 대략적인 추정 (4자 = 1토큰)
        return len(text) // 4

    def _make_json_serializable(self, obj, seen=None):
        """SSOT json compatibility helper wrapper."""
        _ = seen
        return to_json_compatible(obj, circular_value=None)

    def count_messages_tokens(self, messages: list[Any]) -> int:
        """Budget estimate including nonzero, explicitly estimated opaque replay."""
        return sum(self.message_token_accounting(msg)["total_tokens"] for msg in messages)

    def count_content_payload_tokens(self, content: Any) -> int:
        """단일 content payload의 텍스트/구조 + media 비용을 함께 계산."""
        return self._count_content_tokens(content) + self._count_media_tokens(content)

    @classmethod
    def _is_chat_message_payload(cls, content: Any) -> bool:
        return isinstance(content, dict) and "role" in content and "content" in content and "type" not in content

    @classmethod
    def _is_chat_messages_payload(cls, content: Any) -> bool:
        return isinstance(content, list) and bool(content) and all(cls._is_chat_message_payload(item) for item in content)

    @classmethod
    def _is_prompt_content_part(cls, part: Any) -> bool:
        if isinstance(part, str):
            return True
        if not isinstance(part, dict):
            return False
        part_type = str(part.get("type", "")).strip().lower()
        return part_type in cls._PROMPT_CONTENT_PART_TYPES

    @classmethod
    def _is_prompt_content_payload(cls, content: Any) -> bool:
        if isinstance(content, dict):
            return cls._is_prompt_content_part(content)
        if isinstance(content, list):
            return all(cls._is_prompt_content_part(part) for part in content)
        return False

    def _count_content_tokens(self, content: Any) -> int:
        """
        content 토큰 수를 계산.

        - 문자열: 기존과 동일하게 직접 계산
        - 구조화 payload(list/dict): text-only 추정 + JSON 직렬화 추정을 비교해 더 큰 값을 사용
          (tool_result/tool_use 등 비텍스트 블록 누락 방지)
        """
        if isinstance(content, str):
            return self.count_tokens(content)

        if self._is_chat_message_payload(content):
            return self.count_messages_tokens([content])

        if self._is_chat_messages_payload(content):
            return self.count_messages_tokens(content)

        if self._is_prompt_content_payload(content):
            return self.count_tokens(content)

        if isinstance(content, (list, dict)):
            text_tokens = self.count_tokens(content)
            structured_tokens = 0
            try:
                serializable = self._make_json_serializable(content)
                counting_projection = sanitize_multimodal_payload(
                    serializable,
                    preserve_semantic_text=True,
                )
                serialized = json.dumps(
                    counting_projection,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                serialized = sanitize_text_payload(
                    serialized,
                    mask_base64_tokens=False,
                )
                structured_tokens = self.count_tokens(serialized)
            except Exception:
                structured_tokens = 0
            return max(text_tokens, structured_tokens)

        return self.count_tokens(content)

    def _count_media_tokens(self, content: Any) -> int:
        """멀티모달 파트의 추가 토큰 비용(추정)을 계산."""
        if not isinstance(content, list):
            return 0

        total = 0
        for part in content:
            if not isinstance(part, dict):
                continue

            part_type = str(part.get("type", "")).lower()
            if part_type in {"image", "image_url"}:
                total += self._resolve_image_token_cost(part)
                continue
            if part_type in {"video", "video_url"}:
                total += self._resolve_video_token_cost(part)
                continue
            if part_type in {"audio", "audio_url"}:
                total += self._resolve_audio_token_cost(part)
                continue
            if part_type == "inline_data":
                mime_type = str(part.get("mime_type", "")).lower()
                if mime_type.startswith("image/"):
                    total += self._resolve_image_token_cost(part)
                elif mime_type.startswith("video/"):
                    total += self._resolve_video_token_cost(part)
                elif mime_type.startswith("audio/"):
                    total += self._resolve_audio_token_cost(part)
                elif mime_type == "application/pdf":
                    total += self._resolve_pdf_token_cost(part)
                continue

            if part_type in {"file", "file_url"}:
                total += self._resolve_file_part_token_cost(part)

        return total

    def _normalized_media_resolution_level(self, part: dict[str, Any], *, allow_ultra_high: bool) -> str | None:
        return normalize_media_resolution_level(
            part.get("media_resolution", part.get("mediaResolution")),
            model_name=self.model,
            allow_ultra_high=allow_ultra_high,
        )

    def _resolve_image_token_cost(self, part: dict[str, Any]) -> int:
        resolution = self._normalized_media_resolution_level(part, allow_ultra_high=True)
        width, height = self._image_part_dimensions(part)
        provider_cost = resolve_provider_media_token_cost(
            model_name=self.model,
            media_kind="image",
            resolution=resolution,
            width=width,
            height=height,
            detail=self._image_part_detail(part),
        )
        if provider_cost is not None:
            return provider_cost
        return self._IMAGE_TOKEN_COST

    @staticmethod
    def _image_part_detail(part: dict[str, Any]) -> str | None:
        """Read ``detail`` from either the nested image_url block or the part."""
        for container in (part.get("image_url"), part):
            if isinstance(container, dict):
                detail = container.get("detail")
                if isinstance(detail, str) and detail.strip():
                    return detail
        return None

    @classmethod
    def _image_part_dimensions(cls, part: dict[str, Any]) -> tuple[int | None, int | None]:
        """Pixel size of the image that actually goes on the wire.

        Explicit fields win. Otherwise the encoded payload's header is read: that
        is the size after our own normalization, which is what the provider bills,
        and reading a header does not decode pixels.
        """
        for container in (part.get("image_url"), part):
            if isinstance(container, dict):
                width = container.get("width")
                height = container.get("height")
                if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
                    return width, height

        url = None
        image_url = part.get("image_url")
        if isinstance(image_url, dict):
            url = image_url.get("url")
        elif isinstance(image_url, str):
            url = image_url
        if not isinstance(url, str):
            url = part.get("url")
        return cls._data_url_dimensions(url)

    @staticmethod
    def _data_url_dimensions(url: Any) -> tuple[int | None, int | None]:
        if not isinstance(url, str) or not url.startswith("data:"):
            return None, None
        header, separator, payload = url.partition(",")
        if not separator or "base64" not in header.lower():
            return None, None
        try:
            import base64
            import io

            from PIL import Image

            # A header-sized prefix is enough for Image.open to report the size.
            prefix_chars = 65_536 - (65_536 % 4)
            raw = base64.b64decode(payload[:prefix_chars])
            with Image.open(io.BytesIO(raw)) as image:
                return int(image.width), int(image.height)
        except Exception:
            return None, None

    def _resolve_video_token_cost(self, part: dict[str, Any]) -> int:
        duration_based_cost = self._resolve_duration_token_cost(part, tokens_per_second=self._VIDEO_TOKENS_PER_SECOND)
        if duration_based_cost is not None:
            return duration_based_cost

        resolution = self._normalized_media_resolution_level(part, allow_ultra_high=True)
        provider_cost = resolve_provider_media_token_cost(
            model_name=self.model,
            media_kind="video",
            resolution=resolution,
        )
        if provider_cost is not None:
            return provider_cost
        return self._VIDEO_TOKEN_COST

    def _resolve_audio_token_cost(self, part: dict[str, Any]) -> int:
        # Audio rate is model-scoped: ``_AUDIO_TOKENS_PER_SECOND`` is Gemini's
        # published rate, and OpenAI's audio understanding publishes a different
        # one (GPT-6.3 Astra: ~600 tokens per minute of audio in the context
        # window). Reusing the neutral default would overstate an OpenAI prompt
        # by 3.2x and shrink the usable budget for no reason.
        tokens_per_second = (
            _audio_tokens_per_second_for_model(self.model)
            or self._AUDIO_TOKENS_PER_SECOND
        )
        duration_based_cost = self._resolve_duration_token_cost(part, tokens_per_second=tokens_per_second)
        if duration_based_cost is not None:
            return duration_based_cost
        return self._AUDIO_TOKEN_COST

    @staticmethod
    def _coerce_positive_float(value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            numeric = float(value)
        elif isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            try:
                numeric = float(stripped)
            except ValueError:
                return None
        else:
            return None

        if numeric <= 0:
            return None
        return numeric

    def _resolve_duration_seconds(self, part: dict[str, Any]) -> float | None:
        containers = [part]
        for nested_key in ("metadata", "generation_info"):
            nested = part.get(nested_key)
            if isinstance(nested, dict):
                containers.append(nested)

        for container in containers:
            for key in ("duration_seconds", "video_duration_seconds", "audio_duration_seconds", "seconds"):
                value = self._coerce_positive_float(container.get(key))
                if value is not None:
                    return value

            duration_ms = self._coerce_positive_float(container.get("duration_ms"))
            if duration_ms is not None:
                return duration_ms / 1000.0

            duration = self._coerce_positive_float(container.get("duration"))
            if duration is not None:
                return duration

        return None

    def _resolve_duration_token_cost(self, part: dict[str, Any], *, tokens_per_second: int) -> int | None:
        duration_seconds = self._resolve_duration_seconds(part)
        if duration_seconds is None:
            return None
        return max(1, int(round(duration_seconds * tokens_per_second)))

    @staticmethod
    def _guess_file_mime_type(part: dict[str, Any]) -> str:
        return guess_file_mime_type(part)

    def _resolve_file_part_token_cost(self, part: dict[str, Any]) -> int:
        mime_type = self._guess_file_mime_type(part)
        if mime_type.startswith("image/"):
            return self._resolve_image_token_cost(part)
        if mime_type.startswith("video/"):
            return self._resolve_video_token_cost(part)
        if mime_type.startswith("audio/"):
            return self._resolve_audio_token_cost(part)
        if mime_type == "application/pdf":
            return self._resolve_pdf_token_cost(part)
        return 0

    def _resolve_pdf_token_cost(self, part: dict[str, Any]) -> int:
        base_page_cost = self._PDF_PAGE_TOKEN_COST
        resolution = self._normalized_media_resolution_level(part, allow_ultra_high=True)
        provider_cost = resolve_provider_media_token_cost(
            model_name=self.model,
            media_kind="pdf",
            resolution=resolution,
        )
        if provider_cost is not None:
            base_page_cost = provider_cost

        page_count = part.get("page_count")
        if isinstance(page_count, int) and page_count > 0:
            return page_count * base_page_cost
        return base_page_cost

    def get_token_limit(self, model: str = None) -> int:
        """모델의 토큰 제한 반환"""
        model = model or self.model

        if not model:
            return self.TOKEN_LIMITS["default"]

        # 정확한 매칭
        if model in self.TOKEN_LIMITS:
            return self.TOKEN_LIMITS[model]

        # 부분 매칭
        for key, limit in self.TOKEN_LIMITS.items():
            if key in model.lower():
                return limit

        return self.TOKEN_LIMITS["default"]

    def calculate_remaining_tokens(self, messages: list[Any], model: str = None) -> int:
        """남은 토큰 수 계산"""
        used = self.count_messages_tokens(messages)
        limit = self.get_token_limit(model)
        return limit - used

    def should_truncate(self, messages: list[Any], model: str = None, threshold: float = 0.8) -> bool:
        """메시지 truncate 필요 여부 확인"""
        used = self.count_messages_tokens(messages)
        limit = self.get_token_limit(model)
        return used > (limit * threshold)
