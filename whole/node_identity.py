"""Per-node public-key identity (v0.9 lane 4), stdlib only.

Until now sync/registry trust was symmetric: ``whole.security``
HMAC-signs sync events and registry manifests with a shared key, so
every node that can *verify* can also *forge*, and a leaked key
compromises the whole fleet. This module gives each node its own
Ed25519 identity (RFC 8032, pure Python via ``whole.webauthn``):

- key generation from a 32-byte seed, sign/verify, fingerprint;
- signed sync/registry envelopes that augment or replace the HMAC
  shape -- the signature covers a domain-separated canonical form,
  and verification requires the node's public key from a *trusted*
  map supplied by the caller (an envelope carrying its own key proves
  nothing on its own);
- a 0600 key file (load refuses group/world-readable files);
- a rotation statement signed by the old key (and countersigned by
  the new key as proof of possession) so peers can follow a key
  change without a shared secret.

Honest limits -- read before shipping
------------------------------------
- **Not constant-time.** Signing and verification are pure Python
  (see ``whole.webauthn``). Unlike WebAuthn verification, node
  signing uses a private seed, so timing side channels are a real
  (if local/remote-measurement-dependent) concern. Treat this as
  production-*shaped*: correct formats and trust rules, to be backed
  by a vetted native Ed25519 implementation before high-value use.
- **The seed is stored in plaintext** in the 0600 key file: no
  passphrase encryption, no HSM/keychain, no threshold signing.
  Anyone who reads the file *is* the node. File permissions and disk
  encryption are the only at-rest protection.
- **Trust is out-of-band.** There is no PKI, directory or revocation
  list here: callers pin trusted public keys/fingerprints (e.g. from
  a fingerprint read over a trusted channel) and decide rotation
  acceptance. A rotation statement proves the old key authorised the
  new one; it cannot help if the old key is already compromised.
- Envelopes are not encrypted; payloads are visible to carriers.
"""
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from .webauthn import (b64url_decode, b64url_encode, ed25519_public_key,
                       ed25519_sign, ed25519_verify, legacy_mode_policy,
                       legacy_mode_warnings)

__all__ = [
    "NodeIdentityError", "NodeIdentity",
    "fingerprint", "canonical_bytes",
    "sign_node_envelope", "verify_node_envelope",
    "sign_sync_envelope", "verify_sync_envelope",
    "sign_registry_manifest", "verify_registry_manifest",
    "create_rotation_statement", "verify_rotation_statement",
    "legacy_mode_policy", "legacy_mode_warnings",
    "node_identity_limitations", "ENVELOPE_FORMAT", "KEY_FILE_FORMAT",
    "ROTATION_FORMAT",
]

ENVELOPE_FORMAT = "whole-node-envelope-v1"
KEY_FILE_FORMAT = "whole-node-key-v1"
ROTATION_FORMAT = "whole-node-rotation-v1"
_PURPOSES = ("sync", "registry", "generic")


class NodeIdentityError(Exception):
    """Structured refusal: stable ``code`` + human message."""

    def __init__(self, code, message, **details):
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")

    def to_dict(self):
        return {"code": self.code, "message": str(self), **self.details}


def node_identity_limitations():
    """Machine-readable honest limits for CLI/runtime to surface."""
    return [
        "pure-Python Ed25519 sign/verify is not constant-time; "
        "back it with a vetted native implementation for "
        "high-value nodes",
        "node seed is stored in plaintext in a 0600 key file "
        "(no passphrase, HSM or keychain)",
        "no PKI/directory/revocation: callers pin trusted public "
        "keys or fingerprints out-of-band",
        "signed envelopes authenticate the node, they do not "
        "encrypt the payload",
    ]


def canonical_bytes(obj):
    """Canonical JSON bytes, matching ``whole.security`` signing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str).encode("utf-8")


def fingerprint(public_key):
    """``SHA256:<hex>`` fingerprint of a 32-byte Ed25519 public key."""
    if not isinstance(public_key, (bytes, bytearray)) \
            or len(public_key) != 32:
        raise NodeIdentityError(
            "invalid_key", "Ed25519 public key must be 32 bytes")
    return "SHA256:" + hashlib.sha256(bytes(public_key)).hexdigest()


def _public_key_bytes(value):
    """Accept raw bytes, base64url or hex public keys from config."""
    if isinstance(value, (bytes, bytearray)) and len(value) == 32:
        return bytes(value)
    if isinstance(value, str):
        for decoder in (lambda v: bytes.fromhex(v), b64url_decode):
            try:
                raw = decoder(value)
            except Exception:
                continue
            if len(raw) == 32:
                return raw
    raise NodeIdentityError(
        "invalid_key",
        "public key must be 32 bytes (raw, hex or base64url)")


class NodeIdentity:
    """One node's Ed25519 identity. The seed never leaves the object
    except through :meth:`save` (0600 file) -- reprs and public dicts
    carry only the public key and fingerprint."""

    def __init__(self, node_id, seed):
        if not isinstance(node_id, str) or not node_id.strip():
            raise NodeIdentityError("invalid_identity",
                                    "node_id must be a non-empty string")
        if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
            raise NodeIdentityError("invalid_key",
                                    "node seed must be exactly 32 bytes")
        self.node_id = node_id.strip()
        self._seed = bytes(seed)
        self.public_key = ed25519_public_key(self._seed)

    @classmethod
    def generate(cls, node_id):
        """Fresh identity from ``secrets`` randomness."""
        return cls(node_id, secrets.token_bytes(32))

    @classmethod
    def from_seed(cls, node_id, seed):
        """Deterministic identity from a 32-byte seed (tests/import)."""
        return cls(node_id, seed)

    @property
    def fingerprint(self):
        return fingerprint(self.public_key)

    def __repr__(self):
        return (f"NodeIdentity({self.node_id!r}, "
                f"fingerprint={self.fingerprint!r})")

    def sign(self, message):
        """64-byte Ed25519 signature over ``message`` bytes."""
        return ed25519_sign(self._seed, bytes(message))

    @staticmethod
    def verify(public_key, message, signature):
        """True iff ``signature`` verifies under ``public_key``."""
        try:
            raw = _public_key_bytes(public_key)
        except NodeIdentityError:
            return False
        return ed25519_verify(raw, bytes(message), signature)

    def to_public_dict(self):
        return {"node_id": self.node_id,
                "algorithm": "Ed25519",
                "public_key_b64url": b64url_encode(self.public_key),
                "public_key_hex": self.public_key.hex(),
                "fingerprint": self.fingerprint}

    # -- key file ------------------------------------------------------

    def save(self, path, *, overwrite=False):
        """Write the seed to ``path`` as JSON with mode 0600.

        Refuses to overwrite an existing file unless asked. The file
        is created with 0600 from the first byte (no window where a
        default-umask file holds the seed)."""
        path = Path(path)
        if path.exists() and not overwrite:
            raise NodeIdentityError(
                "key_file_exists",
                f"key file {path} already exists; pass overwrite=True "
                "only for a deliberate rotation/replacement")
        payload = canonical_bytes({
            "format": KEY_FILE_FORMAT, "node_id": self.node_id,
            "algorithm": "Ed25519",
            "seed_b64url": b64url_encode(self._seed),
            "public_key_b64url": b64url_encode(self.public_key),
            "fingerprint": self.fingerprint}) + b"\n"
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, payload)
        finally:
            os.close(fd)
        return path

    @classmethod
    def load(cls, path):
        """Load a key file, refusing group/world-readable permissions
        and any seed whose public key/fingerprint do not match."""
        path = Path(path)
        mode = path.stat().st_mode & 0o777
        if mode & 0o077:
            raise NodeIdentityError(
                "key_file_permissions",
                f"key file {path} is mode {oct(mode)}; chmod 600 it "
                "before use (anyone who reads it is this node)")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise NodeIdentityError("key_file_invalid",
                                    f"cannot read key file {path}: {exc}")
        if not isinstance(data, dict) \
                or data.get("format") != KEY_FILE_FORMAT:
            raise NodeIdentityError(
                "key_file_invalid",
                f"key file {path} is not a {KEY_FILE_FORMAT} document")
        try:
            seed = b64url_decode(data.get("seed_b64url", ""))
        except Exception:
            raise NodeIdentityError("key_file_invalid",
                                    "key file seed is not base64url")
        identity = cls(data.get("node_id"), seed)
        if data.get("public_key_b64url") not in (
                None, b64url_encode(identity.public_key)) \
                or data.get("fingerprint") not in (
                    None, identity.fingerprint):
            raise NodeIdentityError(
                "key_file_invalid",
                "key file public key/fingerprint do not match its seed")
        return identity


# ----------------------------------------------------------------------
# Signed envelopes (sync / registry)
# ----------------------------------------------------------------------

def _envelope_signing_bytes(unsigned):
    return ENVELOPE_FORMAT.encode("ascii") + b"\x00" \
        + canonical_bytes(unsigned)


def sign_node_envelope(payload, identity, *, purpose="generic",
                       issued_at=None, ttl_seconds=None):
    """Wrap ``payload`` (a JSON-able dict) in a node-signed envelope.

    Replaces/augments the HMAC ``signature`` shape of
    ``whole.security.sign_event``/``sign_manifest``: to augment an
    existing HMAC-signed envelope, pass that whole envelope as the
    payload (adding fields to it directly would break its HMAC).
    """
    if not isinstance(payload, dict):
        raise NodeIdentityError("envelope_invalid",
                                "envelope payload must be a dict")
    if purpose not in _PURPOSES:
        raise NodeIdentityError(
            "envelope_invalid",
            f"purpose must be one of {_PURPOSES}, got {purpose!r}")
    issued = time.time() if issued_at is None else issued_at
    unsigned = {
        "format": ENVELOPE_FORMAT, "purpose": purpose,
        "node_id": identity.node_id, "algorithm": "Ed25519",
        "public_key_b64url": b64url_encode(identity.public_key),
        "fingerprint": identity.fingerprint,
        "issued_at": issued,
        "expires_at": None if ttl_seconds is None else issued + ttl_seconds,
        "payload": payload,
    }
    envelope = dict(unsigned)
    envelope["signature_b64url"] = b64url_encode(
        identity.sign(_envelope_signing_bytes(unsigned)))
    return envelope


def verify_node_envelope(envelope, trusted_public_keys, *,
                         expected_purpose=None, now=None):
    """Verify a node envelope; return its payload.

    ``trusted_public_keys`` maps node_id -> public key (bytes, hex or
    base64url) pinned out-of-band. The key embedded in the envelope
    must match the pinned key exactly -- a self-signed envelope from
    an unknown node is refused, never trusted on its own say-so.
    """
    if not isinstance(envelope, dict) \
            or envelope.get("format") != ENVELOPE_FORMAT:
        raise NodeIdentityError("envelope_invalid",
                                f"envelope format must be {ENVELOPE_FORMAT}")
    if expected_purpose is not None \
            and envelope.get("purpose") != expected_purpose:
        raise NodeIdentityError(
            "envelope_purpose_mismatch",
            f"envelope purpose {envelope.get('purpose')!r} != "
            f"{expected_purpose!r}")
    node_id = envelope.get("node_id")
    if not trusted_public_keys or node_id not in trusted_public_keys:
        raise NodeIdentityError(
            "node_untrusted",
            f"no pinned public key for node {node_id!r}; refusing to "
            "trust the key embedded in the envelope",
            node_id=node_id)
    trusted = _public_key_bytes(trusted_public_keys[node_id])
    try:
        embedded = b64url_decode(envelope.get("public_key_b64url", ""))
        signature = b64url_decode(envelope.get("signature_b64url", ""))
    except Exception:
        raise NodeIdentityError("envelope_invalid",
                                "envelope key/signature is not base64url")
    if not hmac.compare_digest(embedded, trusted) \
            or envelope.get("fingerprint") != fingerprint(trusted):
        raise NodeIdentityError(
            "node_key_mismatch",
            f"envelope key for {node_id!r} does not match the pinned "
            "public key/fingerprint", node_id=node_id)
    expires_at = envelope.get("expires_at")
    if expires_at is not None:
        moment = time.time() if now is None else now
        if moment >= expires_at:
            raise NodeIdentityError("envelope_expired",
                                    "node envelope has expired",
                                    node_id=node_id)
    unsigned = {k: v for k, v in envelope.items()
                if k != "signature_b64url"}
    if not ed25519_verify(trusted, _envelope_signing_bytes(unsigned),
                          signature):
        raise NodeIdentityError(
            "envelope_signature_invalid",
            "node envelope signature does not verify (tampered "
            "payload or wrong key)", node_id=node_id)
    return envelope.get("payload")


def sign_sync_envelope(payload, identity, **kwargs):
    """Node-signed sync envelope (purpose ``sync``)."""
    return sign_node_envelope(payload, identity, purpose="sync", **kwargs)


def verify_sync_envelope(envelope, trusted_public_keys, **kwargs):
    return verify_node_envelope(envelope, trusted_public_keys,
                                expected_purpose="sync", **kwargs)


def sign_registry_manifest(manifest, identity, **kwargs):
    """Node-signed registry manifest envelope (purpose ``registry``)."""
    return sign_node_envelope(manifest, identity, purpose="registry",
                              **kwargs)


def verify_registry_manifest(envelope, trusted_public_keys, **kwargs):
    return verify_node_envelope(envelope, trusted_public_keys,
                                expected_purpose="registry", **kwargs)


# ----------------------------------------------------------------------
# Key rotation
# ----------------------------------------------------------------------

def _rotation_signing_bytes(unsigned):
    return ROTATION_FORMAT.encode("ascii") + b"\x00" \
        + canonical_bytes(unsigned)


def create_rotation_statement(old_identity, new_identity, *,
                              reason=None, issued_at=None):
    """Statement, signed by the old key, authorising ``new_identity``
    to succeed it (same or new node_id). The new key countersigns as
    proof of possession. Peers verify against their pinned old key,
    then pin the new one -- see :func:`verify_rotation_statement`."""
    unsigned = {
        "format": ROTATION_FORMAT,
        "old_node_id": old_identity.node_id,
        "old_public_key_b64url": b64url_encode(old_identity.public_key),
        "old_fingerprint": old_identity.fingerprint,
        "new_node_id": new_identity.node_id,
        "new_public_key_b64url": b64url_encode(new_identity.public_key),
        "new_fingerprint": new_identity.fingerprint,
        "reason": reason,
        "issued_at": time.time() if issued_at is None else issued_at,
    }
    if old_identity.public_key == new_identity.public_key:
        raise NodeIdentityError(
            "rotation_invalid",
            "new key is identical to the old key; nothing to rotate")
    statement = dict(unsigned)
    statement["old_signature_b64url"] = b64url_encode(
        old_identity.sign(_rotation_signing_bytes(unsigned)))
    statement["new_signature_b64url"] = b64url_encode(
        new_identity.sign(_rotation_signing_bytes(unsigned)))
    return statement


def verify_rotation_statement(statement, trusted_old_public_key):
    """Verify a rotation statement against the pinned old public key.

    Returns ``{old_node_id, new_node_id, new_public_key_b64url,
    new_fingerprint, reason, issued_at}`` for the caller to pin.
    Both signatures must verify; a statement signed only by the new
    key (self-appointment) is refused.
    """
    if not isinstance(statement, dict) \
            or statement.get("format") != ROTATION_FORMAT:
        raise NodeIdentityError(
            "rotation_invalid",
            f"rotation format must be {ROTATION_FORMAT}")
    trusted_old = _public_key_bytes(trusted_old_public_key)
    try:
        embedded_old = b64url_decode(
            statement.get("old_public_key_b64url", ""))
        new_public = b64url_decode(
            statement.get("new_public_key_b64url", ""))
        old_signature = b64url_decode(
            statement.get("old_signature_b64url", ""))
        new_signature = b64url_decode(
            statement.get("new_signature_b64url", ""))
    except Exception:
        raise NodeIdentityError("rotation_invalid",
                                "rotation keys/signatures not base64url")
    if not hmac.compare_digest(embedded_old, trusted_old) \
            or statement.get("old_fingerprint") != fingerprint(trusted_old):
        raise NodeIdentityError(
            "node_key_mismatch",
            "rotation statement old key does not match the pinned key")
    if len(new_public) != 32 \
            or statement.get("new_fingerprint") != fingerprint(new_public) \
            or hmac.compare_digest(new_public, trusted_old):
        raise NodeIdentityError("rotation_invalid",
                                "rotation new key/fingerprint is invalid")
    unsigned = {k: v for k, v in statement.items()
                if k not in ("old_signature_b64url",
                             "new_signature_b64url")}
    signing_bytes = _rotation_signing_bytes(unsigned)
    if not ed25519_verify(trusted_old, signing_bytes, old_signature):
        raise NodeIdentityError(
            "rotation_signature_invalid",
            "old key did not sign this rotation statement")
    if not ed25519_verify(new_public, signing_bytes, new_signature):
        raise NodeIdentityError(
            "rotation_signature_invalid",
            "new key did not countersign (no proof of possession)")
    return {"old_node_id": statement.get("old_node_id"),
            "new_node_id": statement.get("new_node_id"),
            "new_public_key_b64url": statement["new_public_key_b64url"],
            "new_fingerprint": statement["new_fingerprint"],
            "reason": statement.get("reason"),
            "issued_at": statement.get("issued_at")}
