"""One-shot secret delivery: a value the Owner types once for a named destination.

Three properties separate this from the login vault, and each one is a decision:

- **Nothing durable is kept.** The login vault exists so a site stays signed in, so its
  credential has to survive the turn. A secret here is spent: once the value has reached
  its destination the RSA key that could decrypt it is destroyed, and no row, journal
  entry, or assistant text ever held the value.
- **The model never sees the value.** The browser seals it against a per-offer public
  key; this process is the only place that can open it. A card that put the value into
  the transcript would leak it into every later context window.
- **The destination is declared and shown.** A secret with no destination is not a card.
  The Owner reads the destination before typing, so the claim being approved is "put this
  value here", not "trust me".
- **The write belongs to one turn.** An offer records the `TurnAnchor` it was minted for and a
  submit must present the same one. This is the rule the login card already follows; without it
  a fence that was never anchored to a turn could be spent by that Owner at any later time.

This is a separate surface rather than a `kait-login` variant because the login parser
fails the whole reply closed unless its payload is exactly ``{"origin"}``: a login card is
an authority claim about one site, and widening that parser would blur two different
claims into one.

Nothing in this module logs a value, a key, or a ciphertext.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from kait_os_main.core.execution.turn_anchor import TurnAnchor

logger = logging.getLogger(__name__)

SECRET_CONTRACT = "kait.secret_surface.v1"
AAD_PREFIX = "kait-secret-v1"
# Long enough that a person can read the card and find the value, short enough that a
# forgotten card is not a standing decryption key.
OFFER_TTL_SECONDS = 900.0
MAX_OFFERS = 32
# The pool is process-wide, so its cap alone lets one authenticated account mint offers until every
# other card is refused. A per-Owner share keeps a single turn's cards from becoming a denial of
# service against everyone else's.
MAX_OFFERS_PER_USER = 8
MAX_ATTEMPTS = 3
MAX_VALUE_CHARS = 8192
MAX_ENV_KEY_CHARS = 100

_ENV_KEY = re.compile(r"[A-Z][A-Z0-9_]{0,99}\Z")
_OAEP = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


@dataclass(slots=True)
class _Offer:
    user_id: UUID
    anchor: TurnAnchor
    private_key: rsa.RSAPrivateKey = field(repr=False)
    expires_at: float
    attempts: int = 0


_offers: dict[str, _Offer] = {}


def _sweep() -> None:
    now = time.monotonic()
    for key_id in [k for k, offer in _offers.items() if now >= offer.expires_at]:
        _offers.pop(key_id, None)


def _destination(raw: Any) -> tuple[str, str] | None:
    """The one destination this card may write, or None.

    Fail closed: an unknown kind, a non-object, or an env key that is not a plain
    upper-case identifier is not a destination. The key shape is checked here rather
    than at the writer because a key the Owner never saw on the card must not reach
    the environment at all.
    """
    if type(raw) is not dict or raw.keys() != {"kind", "key"}:
        return None
    kind, key = raw["kind"], raw["key"]
    if kind != "env" or type(key) is not str or len(key) > MAX_ENV_KEY_CHARS:
        return None
    if not _ENV_KEY.fullmatch(key):
        return None
    return "env", key


# Public alias: the steering notice names this same key in model context, so it must accept exactly
# what a card could have declared rather than a looser shape of its own.
normalize_destination = _destination


def _restore(key_id: str, offer: _Offer) -> None:
    """Return a claimed offer to the pool only when it can still be spent.

    An offer that used its last attempt, or whose TTL has passed, is dropped instead of restored:
    both are states a retry must not be able to re-enter. The pool cap is deliberately not
    re-checked here — this only ever puts back an entry that was just removed, and refusing the
    restore would spend the Owner's card because someone else minted one meanwhile.
    """
    if offer.attempts >= MAX_ATTEMPTS or time.monotonic() >= offer.expires_at:
        return
    _offers[key_id] = offer


def _aad(key_id: str, target: tuple[str, str]) -> bytes:
    """Bind the ciphertext to this offer and this destination.

    Without it a sealed value could be replayed against a different env key, which is
    the one substitution that would matter.
    """
    return json.dumps([AAD_PREFIX, key_id, target[0], target[1]], separators=(",", ":")).encode()


async def issue_offer(user_id: UUID, anchor: TurnAnchor) -> dict[str, str] | None:
    """Mint one sealing key for one card. Returns its public half, never the private one.

    `anchor` is required rather than optional: an offer with no turn is exactly the state this
    module used to allow, and it is what let an unanchored fence write to the Owner's environment.
    """
    _sweep()
    if len(_offers) >= MAX_OFFERS:
        return None
    if sum(1 for offer in _offers.values() if offer.user_id == user_id) >= MAX_OFFERS_PER_USER:
        return None
    key_id = uuid4().hex
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _offers[key_id] = _Offer(user_id, anchor, private_key, time.monotonic() + OFFER_TTL_SECONDS)
    spki = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return {"key_id": key_id, "public_key_spki": base64.b64encode(spki).decode("ascii")}


def _open(offer: _Offer, key_id: str, target: tuple[str, str], envelope: Any) -> str | None:
    """Decrypt one sealed value, or None. Every malformed shape fails closed."""
    if type(envelope) is not dict or envelope.keys() != {"wrapped_key", "iv", "ciphertext"}:
        return None
    try:
        wrapped = base64.b64decode(envelope["wrapped_key"], validate=True)
        iv = base64.b64decode(envelope["iv"], validate=True)
        ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
    except (ValueError, TypeError):
        return None
    if len(iv) != 12 or not ciphertext or len(wrapped) > 1024:
        return None
    clear = b""
    try:
        raw_key = offer.private_key.decrypt(wrapped, _OAEP)
        clear = AESGCM(raw_key).decrypt(iv, ciphertext, _aad(key_id, target))
        payload = json.loads(clear)
    except Exception:
        return None
    finally:
        clear = b""
    if type(payload) is not dict or payload.keys() != {"value"}:
        return None
    value = payload["value"]
    if type(value) is not str or not value or len(value) > MAX_VALUE_CHARS:
        return None
    return value


async def _write(target: tuple[str, str], value: str, *, user_id: UUID, db: Any, label: str | None) -> bool:
    kind, key = target
    if kind != "env":
        return False
    from kait_os_main.services.system.user_env_service import get_user_env_service

    try:
        return bool(await get_user_env_service().set_env(
            db=db, user_id=user_id, key=key, value=value,
            is_secret=True, category="custom", label=label or key,
        ))
    except Exception as exc:
        logger.warning("Secret delivery to env failed (%s)", type(exc).__name__)
        return False


async def deliver(
    *, key_id: str, destination: Any, envelope: Any, user_id: UUID, db: Any,
    anchor: TurnAnchor | None, label: str | None = None,
) -> str:
    """Open one sealed value and write it to its destination. One of the contract verdicts.

    The offer is destroyed on success and after the last attempt that can still succeed,
    so a card cannot be replayed once it has been used. A submit that presents a different turn
    than the offer recorded is an authority failure, not a decryption failure: the offer is dropped
    rather than left live for a later correct-looking attempt.

    The offer is claimed before the first await. That is what makes "one-shot" true when two
    submits of the same sealed value arrive together: the second finds nothing to open instead of
    racing the first to the writer. Only an attempt that wrote nothing restores the offer, so a
    retry after a failed write still succeeds while a duplicate submit cannot.
    """
    _sweep()
    offer = _offers.pop(key_id, None)
    if offer is None:
        return "aborted"
    if offer.user_id != user_id:
        # Not this Owner's offer: refuse without spending it, so guessing an id cannot burn a card.
        _restore(key_id, offer)
        return "aborted"
    if not offer.anchor.admits(anchor):
        return "aborted"
    target = _destination(destination)
    if target is None:
        return "aborted"
    offer.attempts += 1
    value = _open(offer, key_id, target, envelope)
    if value is None:
        _restore(key_id, offer)
        return "retry"
    try:
        stored = await _write(target, value, user_id=user_id, db=db, label=label)
    finally:
        value = ""
    if stored:
        return "stored"
    _restore(key_id, offer)
    return "retry"


def reset_offers() -> None:
    """Drop every live offer. Test and shutdown surface only."""
    _offers.clear()
