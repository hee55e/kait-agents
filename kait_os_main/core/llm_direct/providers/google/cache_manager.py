"""
Gemini Context Caching Manager

Handles creation, retrieval, and management of explicit caches for Gemini API.
Uses a local disk-based map (or potentially DB later) to track cache existence to avoid frequent API calls.
"""

import hashlib
import json
import logging
import time
from typing import Any

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

# Temporary: In-memory registry of caches (In production, this should be persistent like Redis/DB)
# Key: hash(system_instruction + content_hash), Value: {name: str, expire_time: float}
_CACHE_REGISTRY: dict[str, dict[str, Any]] = {}

# Documentation-based minimum token limits for Context Caching
# Default is 1024 if Flash, 4096 if Pro
MIN_CACHE_TOKENS = {
    "flash": 1024,
    "pro": 4096,
}


class GeminiCacheManager:
    """Manages Gemini explicit caches."""

    def __init__(self, client: genai.Client):
        self.client = client

    def _get_min_tokens_for_model(self, model_name: str) -> int:
        """Determine minimum tokens required for caching based on model name."""
        model_lower = model_name.lower()
        if "pro" in model_lower:
            return MIN_CACHE_TOKENS["pro"]
        return MIN_CACHE_TOKENS["flash"]

    @staticmethod
    def _normalize_file_refs(file_refs: list[dict[str, Any]] | None) -> list[dict[str, str]]:
        normalized_refs: list[dict[str, str]] = []
        for file_ref in file_refs or []:
            if not isinstance(file_ref, dict):
                continue

            file_uri = file_ref.get("file_uri") or file_ref.get("uri")
            mime_type = file_ref.get("mime_type") or file_ref.get("mimeType")
            if not isinstance(file_uri, str) or not file_uri.strip():
                continue
            if not isinstance(mime_type, str) or not mime_type.strip():
                continue

            normalized_ref = {
                "file_uri": file_uri.strip(),
                "mime_type": mime_type.strip(),
            }
            display_name = file_ref.get("display_name") or file_ref.get("displayName")
            if isinstance(display_name, str) and display_name.strip():
                normalized_ref["display_name"] = display_name.strip()
            normalized_refs.append(normalized_ref)
        return normalized_refs

    def _compute_hash(self, system_instruction: str | None, file_refs: list[dict[str, Any]] | None = None) -> str:
        """Compute a hash for the cacheable content."""
        hasher = hashlib.sha256()
        if system_instruction:
            hasher.update(system_instruction.encode("utf-8"))

        normalized_refs = self._normalize_file_refs(file_refs)
        if normalized_refs:
            hasher.update(json.dumps(normalized_refs, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        return hasher.hexdigest()

    def _build_cache_contents(self, file_refs: list[dict[str, Any]] | None) -> list[types.Content]:
        normalized_refs = self._normalize_file_refs(file_refs)
        if not normalized_refs:
            return []

        parts = []
        for file_ref in normalized_refs:
            file_data_kwargs = {
                "file_uri": file_ref["file_uri"],
                "mime_type": file_ref["mime_type"],
            }
            if file_ref.get("display_name"):
                file_data_kwargs["display_name"] = file_ref["display_name"]
            parts.append(types.Part(file_data=types.FileData(**file_data_kwargs)))

        return [types.Content(role="user", parts=parts)]

    async def get_or_create_cache(
        self,
        model: str,
        system_instruction: str | None,
        ttl: str = "3600s",  # 1 hour default per docs
        file_refs: list[dict[str, Any]] | None = None,
        estimated_tokens: int = 0,
    ) -> str | None:
        """
        Get an existing cache or create a new one.
        Returns the cache name (e.g. 'caches/...') or None if caching is not applicable.
        
        Note: Current Gemini API requires explicit model version (e.g. gemini-1.5-flash-001) for explicit caching.
        """
        # 1. Validation: Explicit versions usually required (e.g. -001, -002)
        # If model doesn't have a version suffix, explicit caching might fail
        if "-" not in model or not any(char.isdigit() for char in model.split("-")[-1]):
             logger.warning(f"[GeminiCache] Model '{model}' may not support explicit caching. Explicit version suffix (e.g. -001) recommended.")

        # 2. Validation: Caching needs substantial content to be worth it
        min_tokens = self._get_min_tokens_for_model(model)
        
        # If we have estimated tokens, use them. Otherwise use rough character count heuristic.
        # 1 token ~= 4 characters for English
        token_estimate = estimated_tokens or (len(system_instruction or "") // 4)
        
        normalized_file_refs = self._normalize_file_refs(file_refs)
        if not normalized_file_refs and token_estimate < min_tokens:
             logger.debug(f"[GeminiCache] Content too small ({token_estimate} tokens) for explicit caching. Min required: {min_tokens}")
             return None

        cache_key = self._compute_hash(system_instruction, normalized_file_refs)
        
        # 3. Check Registry
        cached_info = _CACHE_REGISTRY.get(cache_key)
        if cached_info:
            expire_time = cached_info.get("expire_time", 0)
            if time.time() < (expire_time - 60): # 1 minute buffer
                # Cache hit!
                logger.info(f"[GeminiCache] Registry Hit: {cached_info['name']}")
                return cached_info["name"]
            else:
                logger.info(f"[GeminiCache] Cache expired or near expiry: {cached_info['name']}")
                del _CACHE_REGISTRY[cache_key]

        # 4. Create Cache
        logger.info(f"[GeminiCache] Creating new explicit cache for key {cache_key[:8]}...")
        
        contents = self._build_cache_contents(normalized_file_refs)
        
        try:
            # Parse TTL
            ttl_seconds = 3600
            if ttl.endswith("s"):
                try:
                    ttl_seconds = int(ttl[:-1])
                except ValueError:
                    pass
            
            config_kwargs = {
                "display_name": f"kait_cache_{cache_key[:8]}",
                "contents": contents,
                "ttl": ttl,
            }
            if system_instruction:
                config_kwargs["system_instruction"] = system_instruction

            config = types.CreateCachedContentConfig(**config_kwargs)
            
            # Async call to create cache
            cache = await self.client.aio.caches.create(
                model=model,
                config=config
            )
            
            # 5. Register
            _CACHE_REGISTRY[cache_key] = {
                "name": cache.name,
                "expire_time": time.time() + ttl_seconds,
                "model": model
            }
            logger.info(f"[GeminiCache] Created explicit cache: {cache.name} (TTL: {ttl})")
            
            return cache.name
            
        except Exception as e:
            logger.warning(f"[GeminiCache] Failed to create explicit cache: {e}")
            return None
