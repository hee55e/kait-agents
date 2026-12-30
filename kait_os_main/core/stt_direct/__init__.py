"""Direct STT provider wiring."""

from typing import Dict, Type

from .base import BaseSTTProvider, STTResult
from .providers.cohere.provider import CohereTranscribeProvider
from .providers.elevenlabs.provider import ElevenLabsSTTProvider
from .providers.whisper.provider import WhisperProvider
from .providers.generic.provider import GenericSTTProvider
from .registry import STTProviderRegistry

def get_stt_provider(name: str, **kwargs) -> BaseSTTProvider:
    """Return an STT provider instance by name."""
    return STTProviderRegistry.get_instance().create_provider(name, **kwargs)


__all__ = [
    "BaseSTTProvider",
    "STTResult",
    "get_stt_provider",
    "WhisperProvider",
    "ElevenLabsSTTProvider",
    "CohereTranscribeProvider",
]
