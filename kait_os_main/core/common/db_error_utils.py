from __future__ import annotations


def is_failed_transaction_error(exc: Exception) -> bool:
    transaction_error_markers = (
        "infailedsqltransactionerror",
        "can't reconnect until invalid transaction is rolled back",
        "pending rollback",
        "invalid transaction",
        "현재 트랜잭션은 중지",
    )
    candidates = [exc]
    seen: set[int] = set()
    while candidates:
        candidate = candidates.pop(0)
        if candidate is None:
            continue
        marker = id(candidate)
        if marker in seen:
            continue
        seen.add(marker)
        class_name = candidate.__class__.__name__
        if class_name in {"InFailedSQLTransactionError", "PendingRollbackError"}:
            return True
        sqlstate = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if sqlstate == "25P02":
            return True
        nested = getattr(candidate, "orig", None)
        cause = getattr(candidate, "__cause__", None)
        context = getattr(candidate, "__context__", None)
        if nested is not None:
            candidates.append(nested)
        if cause is not None:
            candidates.append(cause)
        if context is not None:
            candidates.append(context)
        candidate_text = str(candidate).lower()
        if any(marker in candidate_text for marker in transaction_error_markers):
            return True
    return False
