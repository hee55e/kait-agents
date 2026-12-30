from __future__ import annotations

from .direct_personal_ingress_admission import DirectPersonalIngressAdmissionMixin
from .direct_personal_ingress_runtime import DirectPersonalIngressRuntimeMixin
from .direct_personal_ingress_support import (
    _DIRECT_PERSONAL_EPHEMERAL_HANDOFF_KEY,
    DirectPersonalIngressAuthorityError,
    DirectPersonalIngressDecision,
    clear_direct_personal_ephemeral_payload,
    consume_direct_personal_ephemeral_payload,
    register_direct_personal_ephemeral_payload,
)


class DirectPersonalConversationIngressMixin(
    DirectPersonalIngressAdmissionMixin,
    DirectPersonalIngressRuntimeMixin,
):
    """Durable personal-ingress admission and runner delivery composition."""


__all__ = [
    "_DIRECT_PERSONAL_EPHEMERAL_HANDOFF_KEY",
    "DirectPersonalConversationIngressMixin",
    "DirectPersonalIngressAuthorityError",
    "DirectPersonalIngressDecision",
    "clear_direct_personal_ephemeral_payload",
    "consume_direct_personal_ephemeral_payload",
    "register_direct_personal_ephemeral_payload",
]
