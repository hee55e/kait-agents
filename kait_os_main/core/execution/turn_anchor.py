"""The turn a card's write is made on behalf of.

Two surfaces present authority claims to the Owner: the login card (drive a site session) and the
one-shot secret card (write a value to a named destination). Both claims are about *this turn*, so
both must name the turn they belong to and both must fail closed when it is missing or does not
match. That rule is declared here once instead of being re-derived per surface — the same reason
`surfaceCatalog` exists on the client, and the reason the two surfaces drifted apart before.

A card with no anchor is not a weaker card, it is a different claim: "trust me" instead of "put
this value here, for the turn you are watching". `secret_delivery` used to accept an offer minted
from `user_id` alone, so a fence that was never anchored to a turn could still be submitted by that
Owner at any later time. This type is what makes that state unrepresentable.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

MAX_TURN_ID_CHARS = 128


@dataclass(frozen=True, slots=True)
class TurnAnchor:
    """One execution, and the turn inside it that a card belongs to.

    `turn_id` is optional because a streaming reply learns its execution id before it learns its
    turn id. When an offer did record a turn, the submit must present the same one; when it did
    not, the execution match is the whole claim.
    """

    execution_id: UUID
    turn_id: str | None = None

    @classmethod
    def parse(cls, execution_id: Any, turn_id: Any = None) -> TurnAnchor | None:
        """Build an anchor from untrusted input, or None. Every malformed shape fails closed."""
        if type(execution_id) is UUID:
            parsed_execution = execution_id
        elif type(execution_id) is str:
            try:
                parsed_execution = UUID(execution_id)
            except (ValueError, AttributeError):
                return None
        else:
            return None
        if turn_id is None:
            return cls(parsed_execution)
        if type(turn_id) is not str:
            return None
        text = turn_id.strip()
        if not text or len(text) > MAX_TURN_ID_CHARS:
            return None
        return cls(parsed_execution, text)

    def admits(self, presented: TurnAnchor | None) -> bool:
        """Whether `presented` is the same claim this anchor recorded.

        A missing presentation never matches. A recorded turn must be presented again, so an
        offer cannot be spent by a different turn of the same execution.
        """
        if presented is None or presented.execution_id != self.execution_id:
            return False
        if self.turn_id is None:
            return True
        return presented.turn_id == self.turn_id
