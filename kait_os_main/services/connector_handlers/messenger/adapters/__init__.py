"""
Messenger Bridge - Adapters Package
"""

from .base import (
    BaseMessengerAdapter,
    MessengerInteractionCapabilities,
    MessengerMessage,
    MessengerMessageTarget,
    MessengerPinAction,
    MessengerReactionAction,
    MessengerResponse,
    WebhookDispatchDirective,
)

__all__ = [
    "BaseMessengerAdapter",
    "MessengerInteractionCapabilities",
    "MessengerMessage",
    "MessengerMessageTarget",
    "MessengerPinAction",
    "MessengerReactionAction",
    "MessengerResponse",
    "WebhookDispatchDirective",
]
