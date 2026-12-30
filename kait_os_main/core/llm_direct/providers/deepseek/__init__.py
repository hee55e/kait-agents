"""DeepSeek V4 Direct provider.

The provider exposes DeepSeek-owned Chat normalization, Flash-only stateless
Responses transport reuse, beta-gated strict tools/assistant prefix, and a
Pro-only ``afim_complete`` method.
"""

from .provider import DeepSeekProvider

__all__ = ["DeepSeekProvider"]
