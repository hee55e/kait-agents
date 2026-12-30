"""
Voyage Embedding Provider

Reference: https://docs.voyageai.com/docs/embeddings
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

from kait_os_main.core.runtime.api_key_manager import APIKeyManager

from ...base import BaseEmbeddingProvider, EmbeddingResult

logger = logging.getLogger(__name__)

DEFAULT_VOYAGE_BASE_URL = "https://api.voyageai.com"
DEFAULT_VOYAGE_EMBEDDINGS_PATH = "/v1/embeddings"

# Voyage rate-limits per API key and returns 429 without a Retry-After header.
# The trial tier is 3 RPM / 10K TPM, so requests must be spaced ~20s apart; the
# generic 1s/2s backoff used elsewhere can never clear that window.
RPM_LIMIT_ENV = "VOYAGE_RPM_LIMIT"
TPM_LIMIT_ENV = "VOYAGE_TPM_LIMIT"
DEFAULT_429_FLOOR_SECONDS = 20.0
MAX_429_ATTEMPTS = 6

# Voyage bills/limits on tokens, not characters. Measured on this corpus at
# voyage-4: ~0.51 tokens per character. Round up so a burst never overshoots
# the minute budget and turns into a 429 storm.
TOKENS_PER_CHAR_ESTIMATE = 0.55
RATE_WINDOW_SECONDS = 60.0

MODEL_CONFIGS: dict[str, dict[str, int]] = {
    "voyage-4-large": {"dimensions": 1024, "max_input": 32000},
    "voyage-4": {"dimensions": 1024, "max_input": 32000},
    "voyage-4-lite": {"dimensions": 1024, "max_input": 32000},
    "voyage-3-large": {"dimensions": 1024, "max_input": 32000},
    "voyage-3.5": {"dimensions": 1024, "max_input": 32000},
    "voyage-3.5-lite": {"dimensions": 1024, "max_input": 32000},
    "voyage-code-3": {"dimensions": 1024, "max_input": 32000},
    "voyage-finance-2": {"dimensions": 1024, "max_input": 32000},
    "voyage-law-2": {"dimensions": 1024, "max_input": 16000},
    "voyage-multimodal-3": {"dimensions": 1024, "max_input": 32000},
}

DIMENSION_TUNABLE_MODELS = {
    "voyage-4-large",
    "voyage-4",
    "voyage-4-lite",
    "voyage-3-large",
    "voyage-3.5",
    "voyage-3.5-lite",
    "voyage-code-3",
}


class VoyageEmbeddingProvider(BaseEmbeddingProvider):
    """Voyage AI embedding provider using the HTTP API."""

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self.api_key = APIKeyManager.get_api_key_sync(
            "voyage", api_key=config.get("api_key"), api_key_env="VOYAGE_API_KEY"
        )
        self.model = config.get("model", "voyage-3.5")
        self.base_url = str(config.get("base_url") or DEFAULT_VOYAGE_BASE_URL).rstrip("/")
        self.endpoint_path = str(config.get("endpoint_path") or DEFAULT_VOYAGE_EMBEDDINGS_PATH)
        self.timeout = float(config.get("timeout") or 30.0)
        self._batch_size = int(config.get("batch_size") or 100)
        self.output_dtype = config.get("output_dtype")
        self.truncation = config.get("truncation")
        self._client: httpx.AsyncClient | None = None
        # httpx.AsyncClient is bound to the loop that created it; a cached client
        # reused from another loop fails with "Event loop is closed".
        self._client_loop: object | None = None

        # Client-side pacing. When unset, no artificial delay is added and only
        # 429 responses are retried; when set, requests are serialized to that
        # rate so a bulk reindex does not spend its time bouncing off 429s.
        rpm_limit = config.get("rpm_limit")
        if rpm_limit in (None, ""):
            raw_rpm = os.getenv(RPM_LIMIT_ENV, "").strip()
            rpm_limit = int(raw_rpm) if raw_rpm.isdigit() and int(raw_rpm) > 0 else None
        self._rpm_limit = int(rpm_limit) if rpm_limit else None
        self._min_interval = (60.0 / self._rpm_limit) if self._rpm_limit else 0.0
        self._last_request_at = 0.0
        self._request_lock = asyncio.Lock()

        # Token budget for the same window. RPM alone is not enough: one large
        # batch can exhaust the per-minute token allowance while staying under
        # the request count, which also returns 429.
        tpm_limit = config.get("tpm_limit")
        if tpm_limit in (None, ""):
            raw_tpm = os.getenv(TPM_LIMIT_ENV, "").strip()
            tpm_limit = int(raw_tpm) if raw_tpm.isdigit() and int(raw_tpm) > 0 else None
        self._tpm_limit = int(tpm_limit) if tpm_limit else None
        self._token_window: list[tuple[float, int]] = []

        model_config = MODEL_CONFIGS.get(self.model, MODEL_CONFIGS["voyage-3.5"])
        self._default_dims = model_config["dimensions"]
        self._max_input = model_config["max_input"]
        self._configured_output_dimension = self._coerce_output_dimension(
            config.get("output_dimension", config.get("dimensions"))
        )
        self.dimensions = self._configured_output_dimension or self._default_dims

    def _coerce_output_dimension(self, value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            dimension = int(value)
        except (TypeError, ValueError):
            logger.warning("[Voyage Embedding] Invalid output dimension '%s'; ignoring", value)
            return None
        if dimension <= 0:
            logger.warning("[Voyage Embedding] Non-positive output dimension '%s'; ignoring", value)
            return None
        if self.model not in DIMENSION_TUNABLE_MODELS:
            logger.warning(
                "[Voyage Embedding] Model '%s' does not advertise variable output dimensions; ignoring %s",
                self.model,
                dimension,
            )
            return None
        return dimension

    def _resolve_output_dimension(self, **kwargs) -> int | None:
        override = kwargs.get("output_dimension", kwargs.get("dimensions"))
        if override is not None:
            return self._coerce_output_dimension(override)
        return self._configured_output_dimension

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
            if not self.api_key:
                raise ValueError("Voyage API key is required")
            self._client = httpx.AsyncClient(
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout,
            )
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        self._client_loop = None
        if client is not None:
            close = getattr(client, "aclose", None)
            if callable(close):
                await close()

    def _build_payload(self, texts: list[str], *, input_type: str | None, **kwargs) -> dict[str, Any]:
        if self.model.startswith("voyage-multimodal-"):
            raise ValueError(
                "Multimodal models require /v1/multimodalembeddings and inputs/content; "
                "unsupported by this text adapter"
            )
        payload: dict[str, Any] = {
            "input": texts,
            "model": self.model,
        }

        resolved_input_type = kwargs.get("input_type", input_type)
        if resolved_input_type:
            payload["input_type"] = resolved_input_type

        output_dimension = self._resolve_output_dimension(**kwargs)
        if output_dimension:
            payload["output_dimension"] = output_dimension

        output_dtype = self._resolve_output_dtype(**kwargs)
        if output_dtype:
            payload["output_dtype"] = output_dtype

        truncation = kwargs.get("truncation", self.truncation)
        if truncation is not None:
            payload["truncation"] = truncation

        return payload

    def _resolve_output_dtype(self, **kwargs) -> Any:
        output_dtype = kwargs.get("output_dtype", self.output_dtype)
        # An empty override must not silently turn a packed configuration into float.
        selected_dtype = output_dtype or self.output_dtype
        if selected_dtype in ("binary", "ubinary"):
            raise ValueError(
                f"Voyage output_dtype={selected_dtype!r} is bit-packed and unsupported by "
                "the plain numeric vector contract; explicitly select float, int8 or uint8"
            )
        return output_dtype

    def _estimate_tokens(self, texts: list[str]) -> int:
        return max(1, int(sum(len(t) for t in texts) * TOKENS_PER_CHAR_ESTIMATE))

    async def _wait_for_slot(self, estimated_tokens: int = 0) -> None:
        """Hold the request until both the RPM spacing and TPM budget allow it."""
        if self._min_interval <= 0 and self._tpm_limit is None:
            return
        async with self._request_lock:
            loop = asyncio.get_running_loop()
            now = loop.time()

            if self._min_interval > 0:
                wait = self._min_interval - (now - self._last_request_at)
                if wait > 0:
                    await asyncio.sleep(wait)
                    now = loop.time()

            if self._tpm_limit is not None:
                self._token_window = [
                    (ts, tok) for ts, tok in self._token_window
                    if now - ts < RATE_WINDOW_SECONDS
                ]
                used = sum(tok for _, tok in self._token_window)
                # A single request larger than the whole budget can never fit;
                # send it alone after the window drains instead of looping.
                needed = min(estimated_tokens, self._tpm_limit)
                while self._token_window and used + needed > self._tpm_limit:
                    oldest_ts, oldest_tok = self._token_window[0]
                    sleep_for = RATE_WINDOW_SECONDS - (now - oldest_ts) + 0.5
                    if sleep_for > 0:
                        await asyncio.sleep(sleep_for)
                    now = loop.time()
                    self._token_window = [
                        (ts, tok) for ts, tok in self._token_window
                        if now - ts < RATE_WINDOW_SECONDS
                    ]
                    used = sum(tok for _, tok in self._token_window)
                self._token_window.append((now, needed))

            self._last_request_at = now

    async def _post_with_rate_limit(self, payload: dict[str, Any]) -> httpx.Response:
        """POST with 429-aware retry that respects Voyage's per-minute window.

        Voyage omits Retry-After, so the wait must be derived from the minute
        window itself. A short exponential backoff would burn every attempt
        inside the same blocked window and turn a transient limit into a
        permanent indexing failure.
        """
        client = self._get_client()
        url = f"{self.base_url}{self.endpoint_path}"
        estimated_tokens = self._estimate_tokens(payload.get("input") or [])
        last_response: httpx.Response | None = None

        for attempt in range(MAX_429_ATTEMPTS):
            await self._wait_for_slot(estimated_tokens)
            response = await client.post(url, json=payload)
            if response.status_code != 429:
                response.raise_for_status()
                return response

            last_response = response
            if attempt == MAX_429_ATTEMPTS - 1:
                break

            retry_after = response.headers.get("retry-after")
            if retry_after:
                try:
                    delay = max(float(retry_after), 1.0)
                except ValueError:
                    delay = DEFAULT_429_FLOOR_SECONDS * (attempt + 1)
            else:
                delay = max(DEFAULT_429_FLOOR_SECONDS, self._min_interval) * (attempt + 1)
            logger.warning(
                "[Voyage Embedding] 429 rate limited; waiting %.1fs (attempt %d/%d)",
                delay,
                attempt + 1,
                MAX_429_ATTEMPTS,
            )
            await asyncio.sleep(delay)

        assert last_response is not None
        last_response.raise_for_status()
        return last_response

    async def _request_embeddings(
        self,
        texts: list[str],
        *,
        input_type: str | None,
        **kwargs,
    ) -> tuple[list[list[float]], dict[str, Any]]:
        payload = self._build_payload(texts, input_type=input_type, **kwargs)
        response = await self._post_with_rate_limit(payload)
        response_json = response.json()
        data = response_json.get("data") or []
        sorted_items = sorted(
            (item for item in data if isinstance(item, dict)),
            key=lambda item: int(item.get("index", 0)),
        )
        embeddings = [item.get("embedding") or [] for item in sorted_items]
        return embeddings, response_json

    async def embed_query(self, text: str, **kwargs) -> list[float]:
        embeddings, _response_json = await self._request_embeddings([text], input_type="query", **kwargs)
        return embeddings[0] if embeddings else []

    def _split_by_token_budget(self, texts: list[str]) -> list[list[str]]:
        """Split a batch so no single request exceeds the per-minute token budget.

        Batching by item count alone lets one request carry more tokens than the
        whole minute allowance, which Voyage rejects with 429 no matter how long
        the caller waits between requests. Requests larger than the budget are
        sent alone (truncated upstream by the model's max_input).
        """
        if self._tpm_limit is None:
            return [
                texts[start : start + self._batch_size]
                for start in range(0, len(texts), self._batch_size)
            ]

        # Leave headroom: the estimate is character-based and the real tokenizer
        # can land slightly higher on code-heavy or non-Latin text.
        budget = max(1, int(self._tpm_limit * 0.9))
        batches: list[list[str]] = []
        current: list[str] = []
        current_tokens = 0

        for text in texts:
            text_tokens = max(1, int(len(text) * TOKENS_PER_CHAR_ESTIMATE))
            if current and (
                current_tokens + text_tokens > budget or len(current) >= self._batch_size
            ):
                batches.append(current)
                current = []
                current_tokens = 0
            current.append(text)
            current_tokens += text_tokens

        if current:
            batches.append(current)
        return batches

    async def embed_documents(self, texts: list[str], **kwargs) -> list[list[float]]:
        if not texts:
            self._resolve_output_dtype(**kwargs)
            return []

        all_embeddings: list[list[float]] = []
        for batch in self._split_by_token_budget(texts):
            embeddings, _response_json = await self._request_embeddings(batch, input_type="document", **kwargs)
            all_embeddings.extend(embeddings)
        return all_embeddings

    async def embed_with_metadata(self, texts: list[str], **kwargs) -> EmbeddingResult:
        if not texts:
            self._resolve_output_dtype(**kwargs)
            return EmbeddingResult(
                embeddings=[],
                model=self.model,
                dimensions=self.get_dimensions(),
                usage={"total_tokens": 0},
                metadata={"provider": "voyage", "batch_size": 0},
            )

        all_embeddings: list[list[float]] = []
        total_tokens = 0
        for batch in self._split_by_token_budget(texts):
            embeddings, response_json = await self._request_embeddings(batch, input_type="document", **kwargs)
            all_embeddings.extend(embeddings)
            usage = response_json.get("usage") or {}
            total_tokens += int(usage.get("total_tokens") or 0)

        return EmbeddingResult(
            embeddings=all_embeddings,
            model=self.model,
            dimensions=len(all_embeddings[0]) if all_embeddings else self.get_dimensions(),
            usage={"total_tokens": total_tokens},
            metadata={"provider": "voyage", "batch_size": len(texts)},
        )

    def _default_dimensions(self) -> int:
        return self._default_dims

    def max_batch_size(self) -> int:
        return self._batch_size

    def max_text_length(self) -> int:
        return self._max_input
