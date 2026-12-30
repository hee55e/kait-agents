from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from .token_ledger_repository_parts.core.lifecycle import TokenLedgerRepositoryLifecycleMixin
from .token_ledger_repository_parts.execution.ledger import TokenLedgerRepositoryLedgerMixin
from .token_ledger_repository_parts.runtime.fallback import TokenLedgerRepositoryFallbackMixin


class TokenLedgerRepository(
    TokenLedgerRepositoryLedgerMixin,
    TokenLedgerRepositoryFallbackMixin,
    TokenLedgerRepositoryLifecycleMixin,
):
    """TokenLedger 영속/조회 리포지토리 퍼블릭 facade."""

    _table_available_cache: bool | None = None
    _missing_table_warning_emitted = False

    def __init__(self, db: AsyncSession):
        self.db = db
