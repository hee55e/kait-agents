"""Shared type contracts for graph validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class ValidationSeverity(Enum):
    """검증 문제 심각도."""

    ERROR = "error"  # 실행 불가
    WARNING = "warning"  # 실행 가능하나 문제 있음
    INFO = "info"  # 참고 사항


@dataclass
class ValidationIssue:
    """검증 문제."""

    severity: ValidationSeverity
    code: str
    message: str
    location: str | None = None
    suggestion: str | None = None


@dataclass
class ValidationResult:
    """검증 결과."""

    is_valid: bool
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == ValidationSeverity.ERROR]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == ValidationSeverity.WARNING]

    def merge(self, other: "ValidationResult") -> "ValidationResult":
        """두 검증 결과 병합."""
        return ValidationResult(is_valid=self.is_valid and other.is_valid, issues=self.issues + other.issues)


__all__ = ["ValidationSeverity", "ValidationIssue", "ValidationResult"]

