"""Revision-indexed materialized projection substrate for ContextBuilder filters.

This package is intentionally inert unless a filter explicitly opts in through
its manifest/materialization policy. Existing filter.apply() behavior remains the
source-compatible fallback path.
"""

from .contracts import (
    MaterializedProjection,
    ProjectionBudget,
    ProjectionCacheDecision,
    ProjectionIdentity,
    ProjectionMaterializationRequest,
    RevisionDependency,
    RevisionVector,
)

__all__ = [
    "MaterializedProjection",
    "ProjectionBudget",
    "ProjectionCacheDecision",
    "ProjectionIdentity",
    "ProjectionMaterializationRequest",
    "RevisionDependency",
    "RevisionVector",
]
