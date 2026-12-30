"""OpenAI Realtime one-shot speech synthesis.

Intentionally not registered as a TTS provider: this package has no
``manifest.json`` and is not imported by ``providers/__init__.py``.
"""

from .provider import (
    DEFAULT_MODEL,
    DEFAULT_VOICE,
    MAX_AUDIO_BYTES,
    MAX_SCRIPT_CHARS,
    SUPPORTED_VOICES,
    synthesis_limits,
    synthesize_wav,
)

__all__ = [
    "DEFAULT_MODEL",
    "DEFAULT_VOICE",
    "MAX_AUDIO_BYTES",
    "MAX_SCRIPT_CHARS",
    "SUPPORTED_VOICES",
    "synthesis_limits",
    "synthesize_wav",
]
