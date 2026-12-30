from __future__ import annotations

from collections.abc import Callable

from kait_os_main.core.common.content import UniversalContent
from kait_os_main.core.sessions import PersonalSession
from kait_os_main.schemas.conversation import ConversationTurnRequest

_MESSENGER_BRIDGE_SOURCE = "messenger_bridge"


def resolve_personal_session_name(
    *,
    request: ConversationTurnRequest,
    make_default_session_name: Callable[[UniversalContent | None], str] | None = None,
) -> str | None:
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    if metadata.get("source") == _MESSENGER_BRIDGE_SOURCE:
        return None

    builder = (
        make_default_session_name
        if callable(make_default_session_name)
        else PersonalSession.make_default_session_name
    )
    return builder(request.user_message)
