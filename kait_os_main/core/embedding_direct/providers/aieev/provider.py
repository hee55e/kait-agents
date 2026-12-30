"""
AIEEV Embedding Provider.

AIEEV serves each model behind its own OpenAI-compatible endpoint:

    https://ap-1.aieev.cloud/endpoints/<endpoint-slug>/v1

The model id is namespaced (``qwen/qwen3-embedding-8b``) and is *not* the same
string as the endpoint slug (``qwen3-embedding-8b``), so both are configurable
independently.

Contract notes measured against the live endpoint (2026-12-06):

* ``qwen/qwen3-embedding-8b`` returns **4096** dimensions and rejects the
  ``dimensions`` parameter outright:
  ``Model 'qwen/qwen3-embedding-8b' does not support Matryoshka embeddings;
  dimensions must be unset``. The public model card advertises MRL 32-4096, but
  the AIEEV serving path does not expose it. Sending ``dimensions`` is therefore
  a guaranteed 400, so it is dropped with a warning instead of forwarded.
* ``input_type`` is accepted and **does** change the vector (asymmetric
  embedding works).
* No 429 was observed across sequential, concurrent and large-batch probes.

Because the dimension is fixed, a provider switch is not vector-compatible with
the previous 1024-dimension collection; the corpus must be re-embedded.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

from kait_os_main.core.runtime.api_key_manager import APIKeyManager

from ...base import BaseEmbeddingProvider, EmbeddingResult

logger = logging.getLogger(__name__)

DEFAULT_AIEEV_BASE_URL = "https://ap-1.aieev.cloud/endpoints/qwen3-embedding-8b/v1"
DEFAULT_AIEEV_MODEL = "qwen/qwen3-embedding-8b"
DEFAULT_AIEEV_EMBEDDINGS_PATH = "/embeddings"

# Qwen3-Embedding is instruction-aware: retrieval queries are embedded with an
# instruction prefix while documents are embedded bare. Measured on this corpus
# (3,352 notes, 10 Korean queries): top-3 hit rate went 6/10 -> 10/10 with the
# prefix, while ``input_type`` alone changed nothing.
QUERY_INSTRUCTION_ENV = "AIEEV_EMBEDDING_QUERY_INSTRUCTION"
DEFAULT_QUERY_INSTRUCTION = (
    "Given a Korean technical question, retrieve the note that answers it."
)

# AIEEV does not publish per-model rate limits. The endpoint absorbed 10
# sequential, 5 concurrent and 8x4000-char batch calls without a 429, so no
# client-side pacing is applied by default; set rpm_limit to serialize anyway.
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_BATCH_SIZE = 64

MODEL_CONFIGS: dict[str, dict[str, int]] = {
    "qwen/qwen3-embedding-8b": {"dimensions": 4096, "max_input": 32768},
}

# Models served by AIEEV that accept a reduced ``dimensions`` value. Empty for
# now: the one available embedding model has MRL disabled on this serving path.
DIMENSION_TUNABLE_MODELS: set[str] = set()


class AIEEVEmbeddingProvider(BaseEmbeddingProvider):
    """AIEEV-hosted embedding provider over the OpenAI-compatible HTTP API."""

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self.api_key = APIKeyManager.get_api_key_sync(
            "aieev", api_key=config.get("api_key"), api_key_env="AIEEV_API_KEY"
        )
        self.model = config.get("model") or DEFAULT_AIEEV_MODEL
        self.base_url = str(config.get("base_url") or DEFAULT_AIEEV_BASE_URL).rstrip("/")
        self.endpoint_path = str(config.get("endpoint_path") or DEFAULT_AIEEV_EMBEDDINGS_PATH)
        self.timeout = float(config.get("timeout") or DEFAULT_TIMEOUT_SECONDS)
        self._batch_size = int(config.get("batch_size") or DEFAULT_BATCH_SIZE)
        self._client: httpx.AsyncClient | None = None
        # An httpx.AsyncClient is bound to the event loop that created it. This
        # provider is a process-wide singleton, so a second loop (a new worker
        # loop, or any asyncio.run caller) reused a dead client and failed with
        # "Event loop is closed" — measured 2026-12-18 while measuring World
        # passages ranking, where the failure silently degraded to lexical.
        self._client_loop: object | None = None

        model_config = MODEL_CONFIGS.get(self.model, MODEL_CONFIGS[DEFAULT_AIEEV_MODEL])
        self._default_dims = model_config["dimensions"]
        self._max_input = model_config["max_input"]

        # ``dimensions`` is recorded but never sent: this serving path rejects it.
        self._requested_dimensions = self._coerce_dimensions(
            config.get("dimensions", config.get("output_dimension"))
        )
        self.dimensions = self._default_dims

        instruction = config.get("query_instruction")
        if instruction is None:
            instruction = os.getenv(QUERY_INSTRUCTION_ENV, DEFAULT_QUERY_INSTRUCTION)
        self.query_instruction = str(instruction).strip() if instruction else ""

        rpm_limit = config.get("rpm_limit")
        if rpm_limit in (None, ""):
            raw_rpm = os.getenv("AIEEV_EMBEDDING_RPM_LIMIT", "").strip()
            rpm_limit = int(raw_rpm) if raw_rpm.isdigit() and int(raw_rpm) > 0 else None
        self._rpm_limit = int(rpm_limit) if rpm_limit else None
        self._min_interval = (60.0 / self._rpm_limit) if self._rpm_limit else 0.0
        self._last_request_at = 0.0

    def _coerce_dimensions(self, value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            dimension = int(value)
        except (TypeError, ValueError):
            logger.warning("[AIEEV Embedding] Invalid dimensions '%s'; ignoring", value)
            return None
        if dimension <= 0:
            logger.warning("[AIEEV Embedding] Non-positive dimensions '%s'; ignoring", value)
            return None
        if dimension == self._default_dims:
            # The requested value already matches the model's fixed output size.
            return dimension
        if self.model not in DIMENSION_TUNABLE_MODELS:
            logger.warning(
                "[AIEEV Embedding] Model '%s' does not support Matryoshka embeddings on this "
                "serving path; ignoring dimensions=%s and using the fixed %s dimensions",
                self.model,
                dimension,
                self._default_dims,
            )
            return None
        return dimension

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
                raise ValueError("AIEEV API key is required")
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

    def _apply_instruction(self, text: str) -> str:
        if not self.query_instruction:
            return text
        return f"Instruct: {self.query_instruction}\nQuery: {text}"

    def _build_payload(self, texts: list[str], *, input_type: str | None, **kwargs) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": self.model, "input": texts}

        resolved_input_type = kwargs.get("input_type", input_type)
        if resolved_input_type:
            payload["input_type"] = resolved_input_type

        # ``dimensions`` is intentionally never forwarded; see module docstring.
        return payload

    async def _wait_for_slot(self) -> None:
        if self._min_interval <= 0:
            return
        import asyncio

        loop = asyncio.get_running_loop()
        now = loop.time()
        wait = self._min_interval - (now - self._last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
            now = loop.time()
        self._last_request_at = now

    async def _request_embeddings(
        self,
        texts: list[str],
        *,
        input_type: str | None,
        **kwargs,
    ) -> tuple[list[list[float]], dict[str, Any]]:
        payload = self._build_payload(texts, input_type=input_type, **kwargs)
        client = self._get_client()
        url = f"{self.base_url}{self.endpoint_path}"
        await self._wait_for_slot()
        response = await client.post(url, json=payload)
        response.raise_for_status()
        response_json = response.json()
        data = response_json.get('data') if isinstance(response_json, dict) else None
        # A correct count alone cannot prevent a duplicated index from poisoning a different document.
        if (not isinstance(data, list) or len(data) != len(texts)
                or any(not isinstance(item, dict) or type(item.get('index')) is not int for item in data)
                or {item['index'] for item in data} != set(range(len(texts)))):
            raise ValueError('Invalid embedding response alignment')
        embeddings = [item.get('embedding') or [] for item in sorted(data, key=lambda item: item['index'])]
        return embeddings, response_json

    async def embed_query(self, text: str, **kwargs) -> list[float]:
        embeddings, _response_json = await self._request_embeddings(
            [self._apply_instruction(text)], input_type="query", **kwargs
        )
        return embeddings[0] if embeddings else []

    async def embed_documents(self, texts: list[str], **kwargs) -> list[list[float]]:
        if not texts:
            return []

        all_embeddings: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            embeddings, _response_json = await self._request_embeddings(
                batch, input_type="document", **kwargs
            )
            all_embeddings.extend(embeddings)
        return all_embeddings

    async def embed_with_metadata(self, texts: list[str], **kwargs) -> EmbeddingResult:
        if not texts:
            return EmbeddingResult(
                embeddings=[],
                model=self.model,
                dimensions=self.get_dimensions(),
                usage={"prompt_tokens": 0, "total_tokens": 0},
                metadata={"provider": "aieev", "batch_size": 0},
            )

        all_embeddings: list[list[float]] = []
        total_tokens = 0
        response_model = self.model

        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            embeddings, response_json = await self._request_embeddings(
                batch, input_type="document", **kwargs
            )
            all_embeddings.extend(embeddings)
            usage = response_json.get("usage") or {}
            total_tokens += int(usage.get("total_tokens") or 0)
            response_model = response_json.get("model") or response_model

        return EmbeddingResult(
            embeddings=all_embeddings,
            model=response_model,
            dimensions=len(all_embeddings[0]) if all_embeddings else self.get_dimensions(),
            usage={"total_tokens": total_tokens},
            metadata={"provider": "aieev", "batch_size": len(texts)},
        )

    def _default_dimensions(self) -> int:
        return self._default_dims

    def max_batch_size(self) -> int:
        return self._batch_size

    def max_text_length(self) -> int:
        return self._max_input
