"""
Session Binder Implementation

Responsibility:
- Translate Session Participants into Communication Tools.
- Enforce 'Dynamic Enum' logic for recipient selection.

Philosophy:
"Communication is just another Tool."
"""

from typing import Any, List, Dict, Optional
from ..base import BaseBinder

class SessionBinder(BaseBinder):
    @property
    def name(self) -> str:
        return "session_binder"

    async def get_tools(self, context: Any) -> List[Dict[str, Any]]:
        """
        Dynamically generates communication tools based on session participants.
        
        Expected Context:
        - context.session (Session Object)
        - context.current_agent_id (Me)
        """
        session = getattr(context, "session", None)
        my_id = getattr(context, "current_agent_id", None)
        
        if not session:
            return []

        # 1. Get Participants (excluding self)
        # (Assuming session has .participants list or similar)
        participants = getattr(session, "participants", [])
        target_names = [
            p.name for p in participants 
            if getattr(p, "id", None) != my_id
        ]
        
        if not target_names:
            return []

        # 2. Generate 'send_message' Tool with Dynamic Enum
        tool_def = {
            "type": "function",
            "function": {
                "name": "send_message",
                "description": "Send a message to another agent in this session.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "recipient": {
                            "type": "string",
                            "enum": target_names,  # ✅ JIT Binding!
                            "description": f"Who to send to. Available: {', '.join(target_names)}"
                        },
                        "content": {
                            "type": "string",
                            "description": "The message content."
                        }
                    },
                    "required": ["recipient", "content"]
                }
            }
        }
        
        return [tool_def]

    async def resolve_tool(self, tool_name: str, context: Any) -> Optional[Any]:
        # Engine will delegate this to SessionManager usually.
        pass
