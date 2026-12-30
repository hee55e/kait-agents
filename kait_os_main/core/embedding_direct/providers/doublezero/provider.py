"""DoubleZero Billing AI Gemini embedding provider.

The provider owns the endpoint/auth/request/response contract only. Chroma
persistence, Corpus indexing lifecycle, and migration/reindex decisions remain
upper-layer responsibilities.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any

import httpx

from kait_os_main.core.runtime.api_key_manager import APIKeyManager

from ...base import BaseEmbeddingProvider, EmbeddingResult

DEFAULT_DOUBLEZERO_BASE_URL = "https://billing-ai.doublezero.kr"
DEFAULT_DOUBLEZERO_EMBEDDINGS_PATH = "/api/v1/embeddings"
DEFAULT_DOUBLEZERO_MODEL = "gemini-embedding"
DOUBLEZERO_DIMENSIONS = 3072
DOUBLEZERO_MAX_INPUT_TOKENS = 2048
DOUBLEZERO_CONSERVATIVE_MAX_INPUT_UTF8_BYTES = 2048
DOUBLEZERO_MAX_BATCH_ITEMS_OBSERVED = 250
DOUBLEZERO_OVERSIZE_BEHAVIOR_OBSERVED = "accepted_counted_prefix_truncated"
DEFAULT_DOUBLEZERO_BATCH_SIZE = 32

_SAFE_ERROR_CODE_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")


class DoubleZeroEmbeddingError(RuntimeError):
    """Sanitized upstream failure with retry-relevant metadata only."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retry_after = retry_after


class DoubleZeroEmbeddingProvider(BaseEmbeddingProvider):
    """Billing AI adapter for the operational Gemini embedding endpoint."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        _allow_oversize_input_probe: bool = False,
    ):
        explicit_credential = config.get("api" + "_key")
        sanitized_config = dict(config)
        sanitized_config.pop("api" + "_key", None)
        sanitized_config.pop("benchmark_mode", None)  # Legacy benchmark callers remain compatible.
        sanitized_config.pop("allow_oversize_input_probe", None)
        super().__init__(sanitized_config)

        self._credential = APIKeyManager.get_api_key_sync(
            "doublezero",
            explicit_credential,
            api_key_env="DOUBLEZERO_API_KEY",
        )
        self.model = str(config.get("model") or DEFAULT_DOUBLEZERO_MODEL).strip()
        if self.model != DEFAULT_DOUBLEZERO_MODEL:
            raise ValueError(
                f"Unsupported DoubleZero embedding model: {self.model}. "
                f"Supported: {DEFAULT_DOUBLEZERO_MODEL}"
            )

        configured_base_url = str(
            config.get("base_url")
            or os.getenv("DOUBLEZERO_BASE_URL")
            or DEFAULT_DOUBLEZERO_BASE_URL
        ).strip()
        self.base_url = configured_base_url.rstrip("/")
        self.endpoint_path = self._normalize_endpoint_path(
            config.get("endpoint_path") or DEFAULT_DOUBLEZERO_EMBEDDINGS_PATH
        )
        self.timeout = float(config.get("timeout") or 30.0)
        self._batch_size = self._positive_int(
            config.get("batch_size"),
            default=DEFAULT_DOUBLEZERO_BATCH_SIZE,
            name="batch_size",
        )
        self.dimensions = DOUBLEZERO_DIMENSIONS

        self._allow_oversize_input_probe = _allow_oversize_input_probe is True
        self._client: httpx.AsyncClient | None = None
        # httpx.AsyncClient is bound to the loop that created it; a cached client
        # reused from another loop fails with "Event loop is closed".
        self._client_loop: object | None = None

    @staticmethod
    def _positive_int(value: Any, *, default: int, name: str) -> int:
        if value is None or value == "":
            return default
        try:
            result = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"DoubleZero {name} must be a positive integer") from exc
        if result <= 0:
            raise ValueError(f"DoubleZero {name} must be a positive integer")
        return result

    @staticmethod
    def _normalize_endpoint_path(value: Any) -> str:
        path = str(value or DEFAULT_DOUBLEZERO_EMBEDDINGS_PATH).strip()
        if not path:
            return DEFAULT_DOUBLEZERO_EMBEDDINGS_PATH
        return path if path.startswith("/") else f"/{path}"

    def _get_client(self) -> httpx.AsyncClient:
        import asyncio

        try:
            loop: object | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self._client is not None and loop is not None:
            if self._client_loop is None:
                # Client was injected or built outside a loop; adopt it for this loop.
                self._client_loop = loop
            elif self._client_loop is not loop:
                # The cached client belongs to a loop that is no longer running;
                # drop it without awaiting (its transport is already unusable).
                self._client = None
                self._client_loop = None
        if self._client is None:
            if not self._credential:
                raise ValueError(
                    "DoubleZero credential is required via DOUBLEZERO_API_KEY or explicit config"
                )
            self._client = httpx.AsyncClient(
                headers={
                    "Authorization": f"Bearer {self._credential}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout,
            )
            self._client_loop = loop
        return self._client

    @property
    def endpoint_url(self) -> str:
        return f"{self.base_url}{self.endpoint_path}"

    def _validate_inputs(self, input_value: str | list[str]) -> int:
        values = [input_value] if isinstance(input_value, str) else input_value
        if not isinstance(values, list) or not values:
            raise ValueError("DoubleZero embedding input must contain at least one string")
        for index, value in enumerate(values):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("DoubleZero embedding input items must be non-empty strings")
            if self._allow_oversize_input_probe:
                continue
            utf8_bytes = len(value.encode("utf-8"))
            if utf8_bytes > DOUBLEZERO_CONSERVATIVE_MAX_INPUT_UTF8_BYTES:
                raise ValueError(
                    "DoubleZero embedding input item "
                    f"{index} exceeds the conservative operational preflight "
                    f"({utf8_bytes} UTF-8 bytes > "
                    f"{DOUBLEZERO_CONSERVATIVE_MAX_INPUT_UTF8_BYTES}). "
                    "Chunk the input before embedding; exact Gemini tokenization "
                    "is not available locally."
                )
        return len(values)

    @staticmethod
    def _response_error_code(response: httpx.Response) -> str | None:
        """Return only a bounded machine code; upstream prose may echo secret/input text."""
        try:
            payload = response.json()
        except (ValueError, TypeError):
            return None
        if not isinstance(payload, dict):
            return None
        error = payload.get("error")
        raw_code = (
            error.get("code") or error.get("type")
            if isinstance(error, dict)
            else payload.get("code")
        )
        code = str(raw_code).strip() if raw_code is not None else ""
        return code if _SAFE_ERROR_CODE_PATTERN.fullmatch(code) else None

    @classmethod
    def _raise_for_status(cls, response: httpx.Response) -> None:
        if 200 <= response.status_code < 300:
            return
        code = cls._response_error_code(response)
        retry_after = response.headers.get("retry-after")
        message = f"DoubleZero embedding request failed with HTTP {response.status_code}"
        if code:
            message += f" ({code})"
        raise DoubleZeroEmbeddingError(
            message,
            status_code=response.status_code,
            code=code,
            retry_after=retry_after,
        )

    @staticmethod
    def _validate_vector(vector: Any, *, index: int) -> list[float]:
        if not isinstance(vector, list) or len(vector) != DOUBLEZERO_DIMENSIONS:
            actual = len(vector) if isinstance(vector, list) else None
            raise DoubleZeroEmbeddingError(
                f"DoubleZero embedding vector {index} has invalid dimensions: "
                f"expected {DOUBLEZERO_DIMENSIONS}, got {actual}"
            )

        normalized: list[float] = []
        for value in vector:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise DoubleZeroEmbeddingError(
                    f"DoubleZero embedding vector {index} contains a non-numeric value"
                )
            number = float(value)
            if not math.isfinite(number):
                raise DoubleZeroEmbeddingError(
                    f"DoubleZero embedding vector {index} contains a non-finite value"
                )
            normalized.append(number)
        return normalized

    @classmethod
    def _parse_response(
        cls,
        payload: Any,
        *,
        expected_count: int,
        requested_model: str,
    ) -> tuple[list[list[float]], str, dict[str, int]]:
        if not isinstance(payload, dict) or payload.get("object") != "list":
            raise DoubleZeroEmbeddingError("DoubleZero embedding response object must be 'list'")

        response_model = str(payload.get("model") or "").strip()
        if response_model != requested_model:
            raise DoubleZeroEmbeddingError(
                f"DoubleZero embedding response model mismatch: expected {requested_model}, got {response_model or 'missing'}"
            )

        data = payload.get("data")
        if not isinstance(data, list) or len(data) != expected_count:
            actual = len(data) if isinstance(data, list) else None
            raise DoubleZeroEmbeddingError(
                f"DoubleZero embedding response count mismatch: expected {expected_count}, got {actual}"
            )

        by_index: dict[int, list[float]] = {}
        for item in data:
            if not isinstance(item, dict) or item.get("object") != "embedding":
                raise DoubleZeroEmbeddingError(
                    "DoubleZero embedding data items must use object='embedding'"
                )
            raw_index = item.get("index")
            if isinstance(raw_index, bool) or not isinstance(raw_index, int):
                raise DoubleZeroEmbeddingError("DoubleZero embedding response index must be an integer")
            if raw_index < 0 or raw_index >= expected_count or raw_index in by_index:
                raise DoubleZeroEmbeddingError(
                    f"DoubleZero embedding response index coverage is invalid at {raw_index}"
                )
            by_index[raw_index] = cls._validate_vector(item.get("embedding"), index=raw_index)

        expected_indexes = set(range(expected_count))
        if set(by_index) != expected_indexes:
            raise DoubleZeroEmbeddingError(
                "DoubleZero embedding response indexes do not exactly cover the submitted input order"
            )

        usage_payload = payload.get("usage") or {}
        if not isinstance(usage_payload, dict):
            raise DoubleZeroEmbeddingError("DoubleZero embedding usage must be an object")
        usage: dict[str, int] = {}
        for key in ("prompt_tokens", "total_tokens"):
            raw_value = usage_payload.get(key, 0)
            if isinstance(raw_value, bool):
                raise DoubleZeroEmbeddingError(f"DoubleZero embedding usage.{key} must be an integer")
            try:
                parsed_value = int(raw_value or 0)
            except (TypeError, ValueError) as exc:
                raise DoubleZeroEmbeddingError(
                    f"DoubleZero embedding usage.{key} must be an integer"
                ) from exc
            if parsed_value < 0:
                raise DoubleZeroEmbeddingError(
                    f"DoubleZero embedding usage.{key} must be non-negative"
                )
            usage[key] = parsed_value
        if usage["total_tokens"] < usage["prompt_tokens"]:
            raise DoubleZeroEmbeddingError(
                "DoubleZero embedding usage.total_tokens cannot be less than prompt_tokens"
            )

        return [by_index[index] for index in range(expected_count)], response_model, usage

    async def _request_embeddings(
        self,
        input_value: str | list[str],
    ) -> tuple[list[list[float]], str, dict[str, int]]:
        expected_count = self._validate_inputs(input_value)
        try:
            response = await self._get_client().post(
                self.endpoint_url,
                json={"model": self.model, "input": input_value},
            )
        except httpx.HTTPError as exc:
            raise DoubleZeroEmbeddingError(
                f"DoubleZero embedding transport failure: {exc.__class__.__name__}"
            ) from None

        self._raise_for_status(response)
        try:
            payload = response.json()
        except (ValueError, TypeError) as exc:
            raise DoubleZeroEmbeddingError("DoubleZero embedding response is not valid JSON") from exc
        return self._parse_response(
            payload,
            expected_count=expected_count,
            requested_model=self.model,
        )

    async def embed_query(self, text: str, **kwargs: Any) -> list[float]:
        del kwargs
        embeddings, _model, _usage = await self._request_embeddings(text)
        return embeddings[0]

    async def embed_documents(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
        del kwargs
        if not texts:
            return []

        all_embeddings: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            embeddings, _model, _usage = await self._request_embeddings(batch)
            all_embeddings.extend(embeddings)
        return all_embeddings

    async def embed_with_metadata(self, texts: list[str], **kwargs: Any) -> EmbeddingResult:
        del kwargs
        if not texts:
            return EmbeddingResult(
                embeddings=[],
                model=self.model,
                dimensions=self.get_dimensions(),
                usage={"prompt_tokens": 0, "total_tokens": 0},
                metadata={
                    "provider": "doublezero",
                    "batch_size": 0,
                    "request_count": 0,
                    "max_input_tokens_advertised": DOUBLEZERO_MAX_INPUT_TOKENS,
                    "max_input_tokens_effective_observed": DOUBLEZERO_MAX_INPUT_TOKENS,
                    "operational_input_guard": "utf8_bytes_fail_closed",
                    "operational_max_input_utf8_bytes": DOUBLEZERO_CONSERVATIVE_MAX_INPUT_UTF8_BYTES,
                    "max_batch_items_observed": DOUBLEZERO_MAX_BATCH_ITEMS_OBSERVED,
                    "oversize_input_behavior_observed": DOUBLEZERO_OVERSIZE_BEHAVIOR_OBSERVED,
                },
            )

        all_embeddings: list[list[float]] = []
        prompt_tokens = 0
        total_tokens = 0
        response_model = self.model
        request_count = 0
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            embeddings, response_model, usage = await self._request_embeddings(batch)
            all_embeddings.extend(embeddings)
            prompt_tokens += usage["prompt_tokens"]
            total_tokens += usage["total_tokens"]
            request_count += 1

        return EmbeddingResult(
            embeddings=all_embeddings,
            model=response_model,
            dimensions=self.get_dimensions(),
            usage={"prompt_tokens": prompt_tokens, "total_tokens": total_tokens},
            metadata={
                "provider": "doublezero",
                "batch_size": len(texts),
                "client_batch_size": self._batch_size,
                "request_count": request_count,
                "max_input_tokens_advertised": DOUBLEZERO_MAX_INPUT_TOKENS,
                "max_input_tokens_effective_observed": DOUBLEZERO_MAX_INPUT_TOKENS,
                "operational_input_guard": "utf8_bytes_fail_closed",
                "operational_max_input_utf8_bytes": DOUBLEZERO_CONSERVATIVE_MAX_INPUT_UTF8_BYTES,
                "max_batch_items_observed": DOUBLEZERO_MAX_BATCH_ITEMS_OBSERVED,
                "oversize_input_behavior_observed": DOUBLEZERO_OVERSIZE_BEHAVIOR_OBSERVED,
            },
        )

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        self._client_loop = None
        if client is not None:
            close = getattr(client, "aclose", None)
            if callable(close):
                await close()

    def _default_dimensions(self) -> int:
        return DOUBLEZERO_DIMENSIONS

    def max_batch_size(self) -> int:
        return self._batch_size

    def max_text_length(self) -> int:
        return DOUBLEZERO_MAX_INPUT_TOKENS
