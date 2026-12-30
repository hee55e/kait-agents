"""Moonshot AI Kimi LLM Direct provider.

Current contract:
- Global endpoint: ``https://api.moonshot.ai/v1``
- Kimi K3, K2.7 Code, K2.6, K2.5, and Moonshot V1 Chat Completions
- Model-aware reasoning, tool-choice, sampling, structured-output, and multimodal normalization

Official documentation: https://platform.kimi.ai/docs/overview
"""

from .provider import KimiProvider

__all__ = ["KimiProvider"]
