"""Cryptography of the connector control plane (protocol 2): pairing trust, mutual auth, channel binding.

``kait_browser_extension/src/connector_crypto.js`` computes the same values with WebCrypto; the
shared vectors in ``kait_browser_extension/test/fixtures/connector_v2_vectors.json`` pin both
sides (``test_browser_connector_vectors_contract.py`` and the extension's node tests).

Pairing (once, after the owner approves in the browser)::

    shared = ECDH-P256(hub, extension)
    K      = HKDF-SHA256(IKM=shared, salt=SHA-256(ticket),
                         info="kait-connector/2/trust-key\\n{trust_id}\\n{install_id}\\n{extension_id}\\n{code}")

The pairing code only enters HKDF ``info``; it never crosses the wire. It is not a transcript SAS:
a party that could sit between the extension and the hub would see the hub's key confirmation and
could test codes offline. Reaching that position needs the owner's own OS account (loopback socket
plus a same-user process), which is outside the threat model.

Reconnect: the hub proves possession of K first (``server_proof``), the extension second
(``client_proof``). Both then derive per-connection keys from fresh nonces and every control frame
after that travels in a MAC envelope with a per-direction sequence number (channel binding), so a
stale or hijacked loopback port cannot inject or replay a single frame. Relay tokens for data-plane
sessions are derived from the same per-connection base key on both sides and never sent.

Nothing in this module logs; callers must never log keys, tickets, nonces, MACs or tokens.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_GENERATION = 1
TRUST_KEY_BYTES = 32
NONCE_BYTES = 32
TICKET_BYTES = 32
IDENTIFIER_BYTES = 16
ECDH_PUBLIC_BYTES = 65
MAC_BYTES = 32

NONCE_CHARS = 43
TICKET_CHARS = 43
IDENTIFIER_CHARS = 22
MAC_CHARS = 43
ECDH_PUBLIC_CHARS = 87
RELAY_TOKEN_CHARS = 43

LABEL_TRUST_KEY = "kait-connector/2/trust-key"
LABEL_PAIR_SERVER = "kait-connector/2/pair/server"
LABEL_PAIR_EXTENSION = "kait-connector/2/pair/extension"
LABEL_AUTH_SERVER = "kait-connector/2/auth/server"
LABEL_AUTH_EXTENSION = "kait-connector/2/auth/extension"
LABEL_CONNECTION = "kait-connector/2/conn"
LABEL_FRAME = "kait-connector/2/frame"
LABEL_RELAY_TOKEN = "kait-connector/2/relay-token"
LABEL_HOST_TO_EXTENSION = "h2e"
LABEL_EXTENSION_TO_HOST = "e2h"

_B64U = re.compile(r"^[A-Za-z0-9_-]*$")
_PAIRING_CODE = re.compile(r"^[A-Z0-9]{6}$")
_EXTENSION_ID = re.compile(r"^[a-p]{32}$")
ENVELOPE_KEYS = frozenset({"f", "s", "m"})


class ConnectorCryptoError(ValueError):
    """A value on the wire does not have the shape the control protocol requires."""


class EnvelopeError(ConnectorCryptoError):
    """A control frame failed its sequence or MAC check; the connection must be dropped."""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: object, *, length: int | None = None) -> bytes:
    """Strict unpadded base64url decode; ``length`` is the required decoded size."""
    if not isinstance(text, str) or not _B64U.fullmatch(text) or len(text) % 4 == 1:
        raise ConnectorCryptoError("value is not unpadded base64url")
    try:
        decoded = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as exc:  # binascii.Error is a ValueError
        raise ConnectorCryptoError("value is not unpadded base64url") from exc
    if b64u(decoded) != text:
        raise ConnectorCryptoError("value is not canonical base64url")
    if length is not None and len(decoded) != length:
        raise ConnectorCryptoError(f"value must decode to {length} bytes")
    return decoded


def random_b64u(nbytes: int) -> str:
    return b64u(secrets.token_bytes(nbytes))


def new_nonce() -> str:
    return random_b64u(NONCE_BYTES)


def new_ticket() -> str:
    return random_b64u(TICKET_BYTES)


def new_identifier() -> str:
    """22-character identifier (trust id, install id, session key, pairing id); not a secret."""
    return random_b64u(IDENTIFIER_BYTES)


def is_identifier(value: object) -> bool:
    return isinstance(value, str) and len(value) == IDENTIFIER_CHARS and bool(_B64U.fullmatch(value))


def is_nonce(value: object) -> bool:
    return isinstance(value, str) and len(value) == NONCE_CHARS and bool(_B64U.fullmatch(value))


def is_mac(value: object) -> bool:
    return isinstance(value, str) and len(value) == MAC_CHARS and bool(_B64U.fullmatch(value))


def constant_time_equals(expected: str | None, provided: object) -> bool:
    if expected is None or not isinstance(provided, str):
        return False
    return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


# ---------------------------------------------------------------- pairing (ECDH + HKDF)
@dataclass(frozen=True, slots=True)
class EcdhKeyPair:
    private_key: ec.EllipticCurvePrivateKey = field(repr=False)
    public_b64u: str


def generate_ecdh_keypair() -> EcdhKeyPair:
    private_key = ec.generate_private_key(ec.SECP256R1())
    return EcdhKeyPair(private_key, _public_b64u(private_key))


def ecdh_keypair_from_scalar(scalar: int) -> EcdhKeyPair:
    """Deterministic key pair for test vectors only."""
    private_key = ec.derive_private_key(scalar, ec.SECP256R1())
    return EcdhKeyPair(private_key, _public_b64u(private_key))


def _public_b64u(private_key: ec.EllipticCurvePrivateKey) -> str:
    raw = private_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return b64u(raw)


def ecdh_shared_secret(own: EcdhKeyPair, peer_public_b64u: object) -> bytes:
    raw = unb64u(peer_public_b64u, length=ECDH_PUBLIC_BYTES)
    if raw[0] != 0x04:
        raise ConnectorCryptoError("ecdh_public must be an uncompressed P-256 point")
    try:
        peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
        return own.private_key.exchange(ec.ECDH(), peer)
    except (ValueError, InvalidKey) as exc:
        raise ConnectorCryptoError("ecdh_public is not a valid P-256 point") from exc


def trust_key_info(*, trust_id: str, install_id: str, extension_id: str, pairing_code: str) -> str:
    if not _EXTENSION_ID.fullmatch(extension_id):
        raise ConnectorCryptoError("extension_id must be a 32 character extension id")
    if not _PAIRING_CODE.fullmatch(pairing_code):
        raise ConnectorCryptoError("pairing code must be 6 upper-case letters or digits")
    return "\n".join((LABEL_TRUST_KEY, trust_id, install_id, extension_id, pairing_code))


def derive_trust_key(
    shared_secret: bytes,
    *,
    ticket: str,
    trust_id: str,
    install_id: str,
    extension_id: str,
    pairing_code: str,
) -> bytes:
    info = trust_key_info(trust_id=trust_id, install_id=install_id, extension_id=extension_id, pairing_code=pairing_code)
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=TRUST_KEY_BYTES,
        salt=hashlib.sha256(ticket.encode("utf-8")).digest(),
        info=info.encode("utf-8"),
    )
    return hkdf.derive(shared_secret)


# ----------------------------------------------------------------------- MAC messages
def hmac_sha256(key: bytes, message: str | bytes) -> bytes:
    data = message.encode("utf-8") if isinstance(message, str) else message
    return hmac.new(key, data, hashlib.sha256).digest()


def mac_b64u(key: bytes, message: str) -> str:
    return b64u(hmac_sha256(key, message))


def verify_mac(key: bytes, message: str, provided: object) -> bool:
    """Constant-time check of a base64url MAC; a malformed value is simply a mismatch."""
    if not is_mac(provided):
        return False
    assert isinstance(provided, str)
    return hmac.compare_digest(mac_b64u(key, message).encode("ascii"), provided.encode("ascii"))


def pair_server_message(trust_id: str, install_id: str, client_nonce: str, server_nonce: str) -> str:
    return "\n".join((LABEL_PAIR_SERVER, trust_id, install_id, client_nonce, server_nonce))


def pair_extension_message(trust_id: str, install_id: str, server_nonce: str, client_nonce: str) -> str:
    return "\n".join((LABEL_PAIR_EXTENSION, trust_id, install_id, server_nonce, client_nonce))


def auth_server_message(trust_id: str, install_id: str, generation: int, client_nonce: str, server_nonce: str) -> str:
    return "\n".join((LABEL_AUTH_SERVER, trust_id, install_id, str(generation), client_nonce, server_nonce))


def auth_extension_message(trust_id: str, install_id: str, generation: int, server_nonce: str, client_nonce: str) -> str:
    return "\n".join((LABEL_AUTH_EXTENSION, trust_id, install_id, str(generation), server_nonce, client_nonce))


def connection_message(trust_id: str, generation: int, client_nonce: str, server_nonce: str) -> str:
    return "\n".join((LABEL_CONNECTION, trust_id, str(generation), client_nonce, server_nonce))


def frame_message(sequence: int, inner: str) -> str:
    return f"{LABEL_FRAME}\n{sequence}\n{inner}"


def relay_token_message(session_key: str) -> str:
    return f"{LABEL_RELAY_TOKEN}\n{session_key}"


# ------------------------------------------------------------------- channel binding
@dataclass(frozen=True, slots=True)
class ChannelKeys:
    """Per-connection keys; memory only, never persisted or logged."""

    base: bytes = field(repr=False)
    host_to_extension: bytes = field(repr=False)
    extension_to_host: bytes = field(repr=False)


def derive_channel_keys(
    trust_key: bytes, *, trust_id: str, generation: int, client_nonce: str, server_nonce: str
) -> ChannelKeys:
    base = hmac_sha256(trust_key, connection_message(trust_id, generation, client_nonce, server_nonce))
    return ChannelKeys(
        base=base,
        host_to_extension=hmac_sha256(base, LABEL_HOST_TO_EXTENSION),
        extension_to_host=hmac_sha256(base, LABEL_EXTENSION_TO_HOST),
    )


def derive_relay_token(base: bytes, session_key: str) -> str:
    """The data-plane token for one session: both sides compute it, nobody sends it."""
    return mac_b64u(base, relay_token_message(session_key))


def seal_frame(key: bytes, sequence: int, inner: dict[str, object]) -> str:
    """Serialize one inner control frame into its MAC envelope (JSON text)."""
    text = json.dumps(inner, ensure_ascii=False, separators=(",", ":"))
    envelope = {"f": text, "s": sequence, "m": mac_b64u(key, frame_message(sequence, text))}
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))


def open_frame(key: bytes, expected_sequence: int, envelope: object) -> dict[str, object]:
    """Verify sequence and MAC of one envelope, then parse the inner frame.

    Nothing inside ``f`` is looked at before both checks pass.
    """
    if not isinstance(envelope, dict) or set(envelope) != ENVELOPE_KEYS:
        raise EnvelopeError("control frame is not an envelope")
    text, sequence, mac = envelope.get("f"), envelope.get("s"), envelope.get("m")
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence != expected_sequence:
        raise EnvelopeError("control frame sequence is out of order")
    if not isinstance(text, str) or not verify_mac(key, frame_message(sequence, text), mac):
        raise EnvelopeError("control frame MAC does not verify")
    try:
        inner = json.loads(text)
    except ValueError as exc:
        raise EnvelopeError("control frame payload is not JSON") from exc
    if not isinstance(inner, dict) or not isinstance(inner.get("type"), str):
        raise EnvelopeError("control frame payload must be an object with a type")
    return inner


__all__ = [
    "ECDH_PUBLIC_BYTES",
    "ECDH_PUBLIC_CHARS",
    "IDENTIFIER_CHARS",
    "KEY_GENERATION",
    "MAC_CHARS",
    "NONCE_CHARS",
    "RELAY_TOKEN_CHARS",
    "TICKET_CHARS",
    "ChannelKeys",
    "ConnectorCryptoError",
    "EcdhKeyPair",
    "EnvelopeError",
    "auth_extension_message",
    "auth_server_message",
    "b64u",
    "connection_message",
    "constant_time_equals",
    "derive_channel_keys",
    "derive_relay_token",
    "derive_trust_key",
    "ecdh_keypair_from_scalar",
    "ecdh_shared_secret",
    "frame_message",
    "generate_ecdh_keypair",
    "hmac_sha256",
    "is_identifier",
    "is_mac",
    "is_nonce",
    "mac_b64u",
    "new_identifier",
    "new_nonce",
    "new_ticket",
    "open_frame",
    "pair_extension_message",
    "pair_server_message",
    "random_b64u",
    "relay_token_message",
    "seal_frame",
    "trust_key_info",
    "unb64u",
    "verify_mac",
]
