"""Direct TTS provider wiring."""

from typing import Dict, Type

from .base import BaseTTSProvider
from .providers.elevenlabs.provider import ElevenLabsTTSProvider
from .providers.gemini.provider import GeminiTTSProvider
from .providers.generic.provider import GenericTTSProvider
from .registry import TTSProviderRegistry


def get_tts_provider(name: str, **kwargs) -> BaseTTSProvider:
    """Return a TTS provider instance by name."""
    return TTSProviderRegistry.get_instance().create_provider(name, **kwargs)


__all__ = ["BaseTTSProvider", "get_tts_provider"]
