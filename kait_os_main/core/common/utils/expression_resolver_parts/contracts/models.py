from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ExpressionValidationResult:
    """표현식 검증 결과."""

    is_valid: bool
    expression: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    referenced_variables: set[str] = field(default_factory=set)
    referenced_nodes: set[str] = field(default_factory=set)


@dataclass
class BulkValidationResult:
    """여러 표현식의 일괄 검증 결과."""

    all_valid: bool
    results: list[ExpressionValidationResult] = field(default_factory=list)
    total_errors: int = 0
    total_warnings: int = 0

    def add_result(self, result: ExpressionValidationResult) -> None:
        self.results.append(result)
        if not result.is_valid:
            self.all_valid = False
        self.total_errors += len(result.errors)
        self.total_warnings += len(result.warnings)

    def get_error_summary(self) -> str:
        if self.all_valid:
            return "모든 표현식이 유효합니다."

        error_lines = [f"  - {result.expression}: {', '.join(result.errors)}" for result in self.results if result.errors]
        return f"표현식 검증 실패 ({self.total_errors}개 오류):\n" + "\n".join(error_lines)
