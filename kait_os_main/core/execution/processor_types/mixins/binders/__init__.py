"""
KAIT Binders Package

Binders are the bridge between the KAIT World and the Intelligence Engine.
They translate various system capabilities (Graph Edges, Session Participants) into LLM Tools.
"""

from .base import BaseBinder

__all__ = ["BaseBinder"]
