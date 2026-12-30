"""
OpenAI Embedding Provider.

Reference: https://platform.openai.com/docs/guides/embeddings
"""

from __future__ import annotations

import logging
import os
from typing import Any

from kait_os_main.core.runtime.api_key_manager import APIKeyManager

from ...base import BaseEmbeddingProvider, EmbeddingResult

logger = logging.getLogger(__name__)

MODEL_CONFIGS: dict[str, dict[str, int]] = {
    "text-embedding-3-small": {
        "dimensions": 1536,
        "max_input": 8192,
        "batch_size": 2048,
    },
    "text-embedding-3-large": {
        "dimensions": 3072,
        "max_input": 8192,
        "batch_size": 2048,
    },
    "text-embedding-ada-002": {
        "dimensions": 1536,
        "max_input": 8192,
        "batch_size": 2048,
    },
}

DIMENSION_TUNABLE_MODELS = {
    "text-embedding-3-small",
    "text-embedding-3-large",
}

SUPPORTED_ENCODING_FORMATS = {"float"}


class OpenAIEmbeddingProvider(BaseEmbeddingProvider):
    """OpenAI embedding provider."""

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self.api_key = APIKeyManager.get_api_key_sync(
            "openai", api_key=config.get("api_key"), api_key_env="OPENAI_API_KEY"
        )
        self.model = config.get("model", "text-embedding-3-small")
        self._client = None

        model_config = MODEL_CONFIGS.get(self.model, MODEL_CONFIGS["text-embedding-3-small"])
        self._default_dims = model_config["dimensions"]
        self._max_input = model_config["max_input"]
        self._batch_size = int(config.get("batch_size") or model_config["batch_size"])
        self.encoding_format = self._resolve_encoding_format(config.get("encoding_format", "float"))
        self._configured_dimensions = self._coerce_dimensions(config.get("dimensions"))
        self.dimensions = self._configured_dimensions or self._default_dims

    def _coerce_dimensions(self, value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            dimension = int(value)
        except (TypeError, ValueError):
            logger.warning("[OpenAI Embedding] Invalid dimensions '%s'; ignoring", value)
            return None
        if dimension <= 0:
            logger.warning("[OpenAI Embedding] Non-positive dimensions '%s'; ignoring", value)
            return None
        if self.model not in DIMENSION_TUNABLE_MODELS:
            logger.warning(
                "[OpenAI Embedding] Model '%s' does not support dimension shortening; ignoring %s",
                self.model,
                dimension,
            )
            return None
        if dimension > self._default_dims:
            logger.warning(
                "[OpenAI Embedding] Dimensions '%s' exceed model default '%s'; ignoring",
                dimension,
                self._default_dims,
            )
            return None
        return dimension

    def _resolve_dimensions(self, **kwargs) -> int | None:
        override = kwargs.get("dimensions")
        if override is not None:
            return self._coerce_dimensions(override)
        return self._configured_dimensions

    def _resolve_encoding_format(self, value: Any) -> str:
        encoding_format = str(value or "float").strip().lower()
        if encoding_format not in SUPPORTED_ENCODING_FORMATS:
            raise ValueError(
                f"Unsupported OpenAI embedding encoding_format: {encoding_format}. "
                f"Supported: {sorted(SUPPORTED_ENCODING_FORMATS)}"
            )
        return encoding_format

    def _get_client(self):
        """Lazy initialization of OpenAI client."""
        if self._client is None:
            try:
                from openai import AsyncOpenAI
            except ImportError as exc:
                raise ImportError("openai package required. Install with: pip install openai") from exc
            if not self.api_key:
                raise ValueError("OpenAI API key is required")
            self._client = AsyncOpenAI(api_key=self.api_key)
        return self._client

    def _build_request_params(self, input_value: str | list[str], **kwargs) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "input": input_value,
            "encoding_format": self._resolve_encoding_format(kwargs.get("encoding_format", self.encoding_format)),
        }
        dimensions = self._resolve_dimensions(**kwargs)
        if dimensions:
            params["dimensions"] = dimensions
        return params

    async def _request_embeddings(self, input_value: str | list[str], **kwargs) -> tuple[list[list[float]], Any]:
        client = self._get_client()
        response = await client.embeddings.create(**self._build_request_params(input_value, **kwargs))
        sorted_items = sorted(response.data, key=lambda item: int(getattr(item, "index", 0)))
        embeddings = [getattr(item, "embedding", []) for item in sorted_items]
        return embeddings, response

    async def embed_query(self, text: str, **kwargs) -> list[float]:
        try:
            embeddings, _response = await self._request_embeddings(text, **kwargs)
            return embeddings[0] if embeddings else []
        except Exception as exc:
            logger.error("[OpenAI Embedding] Query embedding failed: %s", exc)
            raise

    async def embed_documents(self, texts: list[str], **kwargs) -> list[list[float]]:
        if not texts:
            return []

        all_embeddings: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            try:
                embeddings, _response = await self._request_embeddings(batch, **kwargs)
                all_embeddings.extend(embeddings)
            except Exception as exc:
                logger.error("[OpenAI Embedding] Batch %s failed: %s", start // self._batch_size, exc)
                raise
        return all_embeddings

    async def embed_with_metadata(self, texts: list[str], **kwargs) -> EmbeddingResult:
        resolved_encoding_format = self._resolve_encoding_format(kwargs.get("encoding_format", self.encoding_format))
        if not texts:
            return EmbeddingResult(
                embeddings=[],
                model=self.model,
                dimensions=self.get_dimensions(),
                usage={"prompt_tokens": 0, "total_tokens": 0},
                metadata={
                    "provider": "openai",
                    "batch_size": 0,
                    "encoding_format": resolved_encoding_format,
                },
            )

        all_embeddings: list[list[float]] = []
        prompt_tokens = 0
        total_tokens = 0
        response_model = self.model

        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            embeddings, response = await self._request_embeddings(batch, **kwargs)
            all_embeddings.extend(embeddings)
            usage = getattr(response, "usage", None)
            prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
            total_tokens += int(getattr(usage, "total_tokens", 0) or 0)
            response_model = getattr(response, "model", response_model) or response_model

        return EmbeddingResult(
            embeddings=all_embeddings,
            model=response_model,
            dimensions=len(all_embeddings[0]) if all_embeddings else self.get_dimensions(),
            usage={
                "prompt_tokens": prompt_tokens,
                "total_tokens": total_tokens,
            },
            metadata={
                "provider": "openai",
                "batch_size": len(texts),
                "encoding_format": resolved_encoding_format,
            },
        )

    def _default_dimensions(self) -> int:
        return self._default_dims

    def max_batch_size(self) -> int:
        return self._batch_size

    def max_text_length(self) -> int:
        return self._max_input
