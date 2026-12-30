"""Composable mixins for EdgeManager responsibilities."""

from .awaits import EdgeAwaitDependenciesMixin
from .indexing import EdgeIndexingMixin
from .routing import EdgeRoutingMixin
from .validation import EdgeValidationMixin

__all__ = [
    "EdgeIndexingMixin",
    "EdgeRoutingMixin",
    "EdgeAwaitDependenciesMixin",
    "EdgeValidationMixin",
]
