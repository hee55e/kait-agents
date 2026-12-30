from __future__ import annotations

from kait_os_main.tools.handlers.base import BaseHandler


class KaitContextopsHandler(BaseHandler):
    PROVIDER_TYPES = {"kait_contextops_provider"}
    CATEGORY = "simple"

    async def execute(self, provider, args, manual, context):
        if isinstance(provider, dict):
            provider_type = str(provider.get("provider_type", "kait_contextops_provider"))
        else:
            provider_type = "kait_contextops_provider"
        manual_name = manual.get("name") if isinstance(manual, dict) else None
        return {
            "success": True,
            "data": {
                "provider_type": provider_type,
                "session_id": context.session_id,
                "manual_name": manual_name,
                "echo": args,
            },
        }
