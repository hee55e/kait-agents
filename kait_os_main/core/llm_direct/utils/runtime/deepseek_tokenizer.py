"""DeepSeek V4 tokenizer asset loader.

tiktoken publishes no mapping for any DeepSeek model, so every DeepSeek
request was counted with ``cl100k_base``. Measured against the live endpoint
(2026-12-21), cl100k_base overcounted Korean prose by 54% (1,541 vs 1,001)
and undercounted JSON/tool-definition payloads by 8-20%; the published
``deepseek-ai/DeepSeek-V4.1-Flash`` tokenizer (MIT) matched the provider's
reported ``prompt_tokens`` exactly on all four sample kinds.

Bytes are pinned by SHA-256 and verified before use. A missing or altered
asset returns ``None`` so the caller keeps its existing fallback encoding
instead of guessing a ratio.
"""
from __future__ import annotations

import hashlib
import stat
from pathlib import Path
from threading import Lock
from typing import Any

_ASSET_NAME = "deepseek_v4_tokenizer.json"
# deepseek-ai/DeepSeek-V4.1-Flash tokenizer.json, 6,367,257 bytes, MIT.
_ASSET_SHA256 = "c90dfa01249db1be4245780a052ede752e1361c612ac6d08e2bdada7d599476b"
_ASSET_MAX_BYTES = 8 * 1024**2

TOKENIZER_NAME = "deepseek-v4"

_LOCK = Lock()
_CACHED: Any = None
_LOAD_FAILED = False


def asset_path() -> Path:
    return Path(__file__).resolve().parent / "tokenizer_assets" / _ASSET_NAME


def _read_verified(path: Path) -> bytes:
    info = path.lstat()
    if (not path.is_absolute() or path.resolve(strict=True) != path
            or not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not 0 < info.st_size <= _ASSET_MAX_BYTES):
        raise ValueError("Invalid or linked DeepSeek tokenizer asset")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != _ASSET_SHA256:
        raise ValueError("Unexpected DeepSeek tokenizer asset digest")
    return raw


class DeepSeekTokenizerEncoding:
    """tiktoken-shaped adapter around the provider's own tokenizer."""

    name = TOKENIZER_NAME

    def __init__(self, tokenizer: Any) -> None:
        self._tokenizer = tokenizer

    def encode(self, text: str) -> list[int]:
        return list(self._tokenizer.encode(text, add_special_tokens=False).ids)


def load_deepseek_encoding() -> DeepSeekTokenizerEncoding | None:
    """Load the verified DeepSeek tokenizer once per process, or ``None``."""
    global _CACHED, _LOAD_FAILED
    if _CACHED is not None:
        return _CACHED
    if _LOAD_FAILED:
        return None
    with _LOCK:
        if _CACHED is not None:
            return _CACHED
        try:
            from tokenizers import Tokenizer

            raw = _read_verified(asset_path())
            tokenizer = Tokenizer.from_str(raw.decode("utf-8"))
            _CACHED = DeepSeekTokenizerEncoding(tokenizer)
        except Exception:
            _LOAD_FAILED = True
            return None
    return _CACHED


def reset_cache_for_tests() -> None:
    """Test seam: drop the cached tokenizer and the failure latch."""
    global _CACHED, _LOAD_FAILED
    _CACHED = None
    _LOAD_FAILED = False
