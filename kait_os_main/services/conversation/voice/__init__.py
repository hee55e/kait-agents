"""Voice conversation domain package."""

from .core import VoiceService
from .core.twilio_entry import (
    TWILIO_STREAM_PATH,
    TWILIO_VOICE_PATH,
    build_call_realtime_config,
    build_twilio_twiml,
    open_twilio_call,
)
from .execution import VoiceTTSSynthesisMixin
from .runtime.twilio_signature import SIGNATURE_HEADER

__all__ = [
    "SIGNATURE_HEADER",
    "TWILIO_STREAM_PATH",
    "TWILIO_VOICE_PATH",
    "VoiceService",
    "VoiceTTSSynthesisMixin",
    "build_call_realtime_config",
    "build_twilio_twiml",
    "open_twilio_call",
]
