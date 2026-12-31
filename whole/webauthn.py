"""Production-shaped WebAuthn verification (v0.9 lane 4), stdlib only.

This replaces the *verification* half of the HMAC test authenticator in
``whole.identity`` (``HMAC-SHA256-TEST-ONLY``, symmetric and therefore
signing-equivalent if leaked) with real asymmetric WebAuthn shapes:

- strict CBOR decoder/encoder (RFC 8949): all major types, definite and
  indefinite lengths, tags, simple/float values, duplicate map keys and
  trailing bytes rejected, depth/size/item limits;
- COSE_Key parsing for EC2/ES256 (-7), OKP/EdDSA (-8) and RSA/RS256
  (-257), private-key parameters refused;
- attestationObject parsing for ``fmt="none"`` and packed
  *self*-attestation, authenticatorData parsing (rpIdHash, UP/UV/BE/BS/
  AT/ED flags, signCount, attested credential data, extensions);
- clientDataJSON validation (type, challenge compared in constant time,
  exact origin allowlist, crossOrigin policy);
- assertion verification: pure-Python ECDSA P-256, pure-Python Ed25519
  (RFC 8032) and RS256 via ``pow()`` PKCS#1 v1.5 with SHA-256;
  sign-count clone detection and user-verification policy.

Honest limits -- read before shipping
------------------------------------
- **Not constant-time.** The pure-Python ECDSA/Ed25519 arithmetic leaks
  timing through big-int operations and branches. Verification uses only
  public keys, so the leak does not expose a private key, but do not use
  the test-support signing helpers (``ecdsa_p256_sign`` /
  ``ed25519_sign``) to custody production private keys; they exist so
  tests and ``whole.node_identity`` can produce fixtures/envelopes
  locally. A production deployment should swap in a vetted native
  verifier behind these same shapes when one is available.
- **No attestation trust chain.** ``fmt="none"`` and packed
  self-attestation are verified; packed with an ``x5c`` chain, FIDO MDS
  metadata, AAGUID allowlists and every other format (``tpm``,
  ``android-key``, ``apple``, ...) are refused as unsupported, never
  silently accepted. You therefore learn "this credential key signed",
  not "a certified authenticator model holds it".
- **No platform authenticator has been tested.** Everything here is
  verified against locally generated keys and RFC test vectors, not
  against a browser, security key or passkey provider. Browser JSON
  transport (base64url fields) is the coordinator's wiring; this module
  takes the raw bytes those fields decode to.
- RSA keys below 2048 bits are refused unless the caller explicitly
  passes a lower ``min_rsa_bits`` (tests do, with known-prime fixtures).
- Sign-count state is the caller's to persist: verification is pure and
  returns the new count; only store it after a successful verify, and
  feed the stored value back as ``stored_sign_count`` next time.
"""
import base64
import hashlib
import hmac
import json
import math
import struct

__all__ = [
    "WebAuthnError", "CBORTag", "CBORSimple", "CBOR_UNDEFINED",
    "decode_cbor", "decode_cbor_prefix", "encode_cbor",
    "b64url_encode", "b64url_decode",
    "parse_cose_key", "parse_authenticator_data",
    "parse_client_data_json", "parse_attestation_object",
    "verify_registration", "verify_assertion",
    "verify_cose_signature", "verify_es256", "verify_eddsa",
    "verify_rs256",
    "ecdsa_p256_public_key", "ecdsa_p256_sign",
    "ed25519_public_key", "ed25519_sign", "ed25519_verify",
    "legacy_mode_policy", "legacy_mode_warnings",
    "webauthn_limitations", "ALG_ES256", "ALG_EDDSA", "ALG_RS256",
]

ALG_ES256 = -7
ALG_EDDSA = -8
ALG_RS256 = -257
_ALG_NAMES = {ALG_ES256: "ES256", ALG_EDDSA: "EdDSA", ALG_RS256: "RS256"}
_LEGACY_ALGORITHM = "HMAC-SHA256-TEST-ONLY"


class WebAuthnError(Exception):
    """Structured refusal: stable ``code`` + human message."""

    def __init__(self, code, message, **details):
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")

    def to_dict(self):
        return {"code": self.code, "message": str(self), **self.details}


def webauthn_limitations():
    """Machine-readable honest limits for CLI/runtime to surface."""
    return [
        "pure-Python ECDSA/Ed25519 verification is not constant-time "
        "(public-key only; signing helpers are test/node fixtures, "
        "not production key custody)",
        "no attestation trust chain or FIDO MDS: fmt=none and packed "
        "self-attestation only; x5c and other formats are refused",
        "no platform authenticator or browser passkey flow has been "
        "tested; verified against generated keys and RFC vectors only",
        "caller must persist sign_count after each successful "
        "assertion and pass it back for clone detection",
    ]


# ----------------------------------------------------------------------
# base64url (strict, unpadded as WebAuthn JSON transport uses)
# ----------------------------------------------------------------------

def b64url_encode(data):
    return base64.urlsafe_b64encode(bytes(data)).rstrip(b"=").decode("ascii")


def b64url_decode(text):
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("ascii")
        except UnicodeDecodeError:
            raise WebAuthnError("invalid_base64url",
                                "base64url value is not ASCII")
    if not isinstance(text, str):
        raise WebAuthnError("invalid_base64url",
                            "base64url value must be a string")
    stripped = text.rstrip("=")
    if "=" in stripped or len(stripped) % 4 == 1 or any(
            c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                     "abcdefghijklmnopqrstuvwxyz0123456789-_"
            for c in stripped):
        raise WebAuthnError("invalid_base64url",
                            f"malformed base64url value {text!r}")
    padded = stripped + "=" * (-len(stripped) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        raise WebAuthnError("invalid_base64url",
                            f"malformed base64url value {text!r}")


# ----------------------------------------------------------------------
# CBOR (RFC 8949), strict
# ----------------------------------------------------------------------

class CBORTag:
    """A CBOR tag (major type 6) wrapping a value."""

    __slots__ = ("tag", "value")

    def __init__(self, tag, value):
        self.tag = tag
        self.value = value

    def __eq__(self, other):
        return isinstance(other, CBORTag) and self.tag == other.tag \
            and self.value == other.value

    def __repr__(self):
        return f"CBORTag({self.tag!r}, {self.value!r})"


class CBORSimple:
    """An unassigned CBOR simple value (major type 7, value >= 32)."""

    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value

    def __eq__(self, other):
        return isinstance(other, CBORSimple) and self.value == other.value

    def __repr__(self):
        return f"CBORSimple({self.value!r})"


class _Undefined:
    def __repr__(self):
        return "CBOR_UNDEFINED"

    def __bool__(self):
        return False


CBOR_UNDEFINED = _Undefined()

_DEFAULT_MAX_SIZE = 262144
_DEFAULT_MAX_DEPTH = 32
_DEFAULT_MAX_ITEMS = 10000


def _freeze_key(value):
    """Hashable, type-tagged form of a decoded value for duplicate
    detection (CBOR ``1`` and ``true`` are distinct keys)."""
    if isinstance(value, bool):
        return ("bool", value)
    if value is None:
        return ("null",)
    if value is CBOR_UNDEFINED:
        return ("undefined",)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, float):
        return ("float", struct.pack(">d", value))
    if isinstance(value, bytes):
        return ("bytes", value)
    if isinstance(value, str):
        return ("text", value)
    if isinstance(value, list):
        return ("array", tuple(_freeze_key(v) for v in value))
    if isinstance(value, dict):
        return ("map", tuple(sorted(
            ((_freeze_key(k), _freeze_key(v)) for k, v in value.items()),
            key=repr)))
    if isinstance(value, CBORTag):
        return ("tag", value.tag, _freeze_key(value.value))
    if isinstance(value, CBORSimple):
        return ("simple", value.value)
    raise WebAuthnError("cbor_invalid", f"unhashable CBOR key {value!r}")


class _CBORReader:
    def __init__(self, data, max_depth, max_items):
        self.data = data
        self.pos = 0
        self.max_depth = max_depth
        self.items_left = max_items

    def _take(self, count):
        if count < 0 or self.pos + count > len(self.data):
            raise WebAuthnError("cbor_truncated",
                                "CBOR input ends unexpectedly")
        chunk = self.data[self.pos:self.pos + count]
        self.pos += count
        return chunk

    def _byte(self):
        return self._take(1)[0]

    def _argument(self, additional):
        """Major-type argument; returns None for indefinite (31)."""
        if additional < 24:
            return additional
        if additional == 24:
            return self._byte()
        if additional == 25:
            return struct.unpack(">H", self._take(2))[0]
        if additional == 26:
            return struct.unpack(">I", self._take(4))[0]
        if additional == 27:
            return struct.unpack(">Q", self._take(8))[0]
        if additional == 31:
            return None
        raise WebAuthnError(
            "cbor_invalid",
            f"reserved additional information {additional} is not valid CBOR")

    def _check_count(self, count, what):
        # Every item costs at least one byte, so a count larger than
        # the remaining input is certainly a lie; refuse before
        # allocating or looping on it.
        if count > len(self.data) - self.pos + 1 or count > self.items_left:
            raise WebAuthnError(
                "cbor_too_large",
                f"CBOR {what} claims {count} items, beyond input/limits")

    def read(self, depth=0):
        if depth > self.max_depth:
            raise WebAuthnError("cbor_too_deep",
                                f"CBOR nesting exceeds {self.max_depth}")
        self.items_left -= 1
        if self.items_left < 0:
            raise WebAuthnError("cbor_too_large",
                                "CBOR item count exceeds limit")
        initial = self._byte()
        major, additional = initial >> 5, initial & 0x1F
        if major == 7:
            return self._simple(additional)
        argument = self._argument(additional)
        if major == 0:
            if argument is None:
                raise WebAuthnError("cbor_invalid",
                                    "indefinite length on unsigned int")
            return argument
        if major == 1:
            if argument is None:
                raise WebAuthnError("cbor_invalid",
                                    "indefinite length on negative int")
            return -1 - argument
        if major in (2, 3):
            return self._string(major, argument, depth)
        if major == 4:
            return self._array(argument, depth)
        if major == 5:
            return self._map(argument, depth)
        # major == 6, tag
        if argument is None:
            raise WebAuthnError("cbor_invalid", "indefinite length on tag")
        return CBORTag(argument, self.read(depth + 1))

    def _string(self, major, length, depth):
        chunks = []
        if length is None:  # indefinite: definite chunks of same major
            total = 0
            while True:
                if self.pos >= len(self.data):
                    raise WebAuthnError("cbor_truncated",
                                        "indefinite string has no break")
                if self.data[self.pos] == 0xFF:
                    self.pos += 1
                    break
                chunk_initial = self.data[self.pos]
                if chunk_initial >> 5 != major \
                        or (chunk_initial & 0x1F) == 31:
                    raise WebAuthnError(
                        "cbor_invalid",
                        "indefinite string chunks must be definite "
                        "strings of the same major type")
                chunk = self.read(depth + 1)
                total += len(chunk)
                if total > len(self.data):
                    raise WebAuthnError("cbor_too_large",
                                        "indefinite string exceeds input")
                chunks.append(chunk)
            return (b"".join(chunks) if major == 2 else "".join(chunks))
        if length > len(self.data) - self.pos:
            raise WebAuthnError("cbor_truncated",
                                "CBOR string length exceeds input")
        raw = self._take(length)
        if major == 2:
            return raw
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise WebAuthnError("cbor_invalid",
                                "CBOR text string is not valid UTF-8")

    def _array(self, length, depth):
        if length is None:
            items = []
            while True:
                if self.pos >= len(self.data):
                    raise WebAuthnError("cbor_truncated",
                                        "indefinite array has no break")
                if self.data[self.pos] == 0xFF:
                    self.pos += 1
                    return items
                items.append(self.read(depth + 1))
        self._check_count(length, "array")
        return [self.read(depth + 1) for _ in range(length)]

    def _map(self, length, depth):
        result = {}
        seen = set()

        def add_pair():
            key = self.read(depth + 1)
            frozen = _freeze_key(key)
            if frozen in seen:
                raise WebAuthnError("cbor_duplicate_key",
                                    f"duplicate CBOR map key {key!r}")
            seen.add(frozen)
            value = self.read(depth + 1)
            try:
                if key in result:
                    # Distinct CBOR keys that collide in Python
                    # (1 vs true vs 1.0): refuse rather than
                    # silently overwrite one with the other.
                    raise WebAuthnError(
                        "cbor_duplicate_key",
                        f"CBOR map key {key!r} collides with an "
                        "earlier key")
                result[key] = value
            except TypeError:
                raise WebAuthnError(
                    "cbor_invalid",
                    f"CBOR map key {key!r} is not usable as a dict key")

        if length is None:
            while True:
                if self.pos >= len(self.data):
                    raise WebAuthnError("cbor_truncated",
                                        "indefinite map has no break")
                if self.data[self.pos] == 0xFF:
                    self.pos += 1
                    return result
                add_pair()
        self._check_count(length * 2, "map")
        for _ in range(length):
            add_pair()
        return result

    def _simple(self, additional):
        if additional < 20:
            raise WebAuthnError(
                "cbor_invalid",
                f"unassigned simple value {additional} must use the "
                "two-byte form")
        if additional == 20:
            return False
        if additional == 21:
            return True
        if additional == 22:
            return None
        if additional == 23:
            return CBOR_UNDEFINED
        if additional == 24:
            value = self._byte()
            if value < 32:
                raise WebAuthnError(
                    "cbor_invalid",
                    f"simple value {value} in two-byte form is reserved")
            return CBORSimple(value)
        if additional == 25:
            return struct.unpack(">e", self._take(2))[0]
        if additional == 26:
            return struct.unpack(">f", self._take(4))[0]
        if additional == 27:
            return struct.unpack(">d", self._take(8))[0]
        raise WebAuthnError(
            "cbor_invalid",
            "break (0xff) outside an indefinite-length item"
            if additional == 31 else
            f"reserved additional information {additional}")


def decode_cbor_prefix(data, *, max_size=_DEFAULT_MAX_SIZE,
                       max_depth=_DEFAULT_MAX_DEPTH,
                       max_items=_DEFAULT_MAX_ITEMS):
    """Decode one CBOR item; return ``(value, bytes_consumed)``."""
    if not isinstance(data, (bytes, bytearray)):
        raise WebAuthnError("cbor_invalid", "CBOR input must be bytes")
    data = bytes(data)
    if len(data) > max_size:
        raise WebAuthnError("cbor_too_large",
                            f"CBOR input of {len(data)} bytes exceeds "
                            f"limit {max_size}")
    if not data:
        raise WebAuthnError("cbor_truncated", "empty CBOR input")
    reader = _CBORReader(data, max_depth, max_items)
    value = reader.read()
    return value, reader.pos


def decode_cbor(data, **limits):
    """Decode exactly one CBOR item; trailing bytes are rejected."""
    value, consumed = decode_cbor_prefix(data, **limits)
    if consumed != len(data):
        raise WebAuthnError(
            "cbor_trailing_bytes",
            f"{len(data) - consumed} trailing byte(s) after CBOR item")
    return value


def _encode_head(major, argument):
    if argument < 24:
        return bytes([(major << 5) | argument])
    if argument < 256:
        return bytes([(major << 5) | 24, argument])
    if argument < 65536:
        return bytes([(major << 5) | 25]) + struct.pack(">H", argument)
    if argument < 4294967296:
        return bytes([(major << 5) | 26]) + struct.pack(">I", argument)
    return bytes([(major << 5) | 27]) + struct.pack(">Q", argument)


def encode_cbor(value):
    """Deterministic CBOR encoding (for fixtures and COSE keys).

    Map keys are ordered by encoded length then bytes (core
    deterministic encoding). Floats use the shortest of half/single/
    double that round-trips.
    """
    if value is True:
        return b"\xf5"
    if value is False:
        return b"\xf4"
    if value is None:
        return b"\xf6"
    if value is CBOR_UNDEFINED:
        return b"\xf7"
    if isinstance(value, CBORSimple):
        if not 32 <= value.value <= 255:
            raise WebAuthnError("cbor_invalid",
                                "simple value must be in 32..255")
        return bytes([0xF8, value.value])
    if isinstance(value, CBORTag):
        return _encode_head(6, value.tag) + encode_cbor(value.value)
    if isinstance(value, int):
        if value >= 0:
            return _encode_head(0, value)
        return _encode_head(1, -1 - value)
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        return _encode_head(2, len(raw)) + raw
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return _encode_head(3, len(raw)) + raw
    if isinstance(value, float):
        if math.isnan(value):
            return b"\xf9\x7e\x00"
        for fmt, head in (("e", 0xF9), ("f", 0xFA)):
            packed = struct.pack(">" + fmt, value)
            if struct.unpack(">" + fmt, packed)[0] == value:
                return bytes([head]) + packed
        return b"\xfb" + struct.pack(">d", value)
    if isinstance(value, (list, tuple)):
        return _encode_head(4, len(value)) + b"".join(
            encode_cbor(item) for item in value)
    if isinstance(value, dict):
        pairs = sorted(
            ((encode_cbor(k), encode_cbor(v)) for k, v in value.items()),
            key=lambda pair: (len(pair[0]), pair[0]))
        return _encode_head(5, len(pairs)) + b"".join(
            k + v for k, v in pairs)
    raise WebAuthnError("cbor_invalid",
                        f"cannot CBOR-encode {type(value).__name__}")


# ----------------------------------------------------------------------
# Signature primitives (pure Python; NOT constant-time, see docstring)
# ----------------------------------------------------------------------

# NIST P-256
_P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_P256_A = _P256_P - 3
_P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_P256_G = (
    0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
    0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)
_P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551


def _p256_add(point, other):
    if point is None:
        return other
    if other is None:
        return point
    x1, y1 = point
    x2, y2 = other
    if x1 == x2 and (y1 + y2) % _P256_P == 0:
        return None
    if point == other:
        slope = (3 * x1 * x1 + _P256_A) * pow(2 * y1, -1, _P256_P)
    else:
        slope = (y2 - y1) * pow(x2 - x1, -1, _P256_P)
    slope %= _P256_P
    x3 = (slope * slope - x1 - x2) % _P256_P
    return x3, (slope * (x1 - x3) - y1) % _P256_P


def _p256_mul(scalar, point):
    """Scalar multiplication in Jacobian coordinates (one modular
    inversion at the end, not one per step). Still not constant-time:
    the branch on each scalar bit is data-dependent."""
    if scalar == 0 or point is None:
        return None
    # Jacobian (X, Y, Z) with affine x = X/Z^2, y = Y/Z^3; Z=0 is
    # the point at infinity.
    result = (0, 1, 0)
    addend = (point[0], point[1], 1)
    while scalar:
        if scalar & 1:
            result = _p256_jacobian_add(result, addend)
        addend = _p256_jacobian_double(addend)
        scalar >>= 1
    x, y, z = result
    if z == 0:
        return None
    z_inv = pow(z, -1, _P256_P)
    return (x * z_inv * z_inv % _P256_P,
            y * z_inv * z_inv * z_inv % _P256_P)


def _p256_jacobian_double(point):
    x, y, z = point
    if z == 0 or y == 0:
        return (0, 1, 0)
    delta = z * z % _P256_P
    gamma = y * y % _P256_P
    beta = x * gamma % _P256_P
    alpha = 3 * (x - delta) * (x + delta) % _P256_P  # a = -3
    x3 = (alpha * alpha - 8 * beta) % _P256_P
    z3 = ((y + z) * (y + z) - gamma - delta) % _P256_P
    y3 = (alpha * (4 * beta - x3) - 8 * gamma * gamma) % _P256_P
    return (x3, y3, z3)


def _p256_jacobian_add(point, other):
    x1, y1, z1 = point
    x2, y2, z2 = other
    if z1 == 0:
        return other
    if z2 == 0:
        return point
    z1z1 = z1 * z1 % _P256_P
    z2z2 = z2 * z2 % _P256_P
    u1 = x1 * z2z2 % _P256_P
    u2 = x2 * z1z1 % _P256_P
    s1 = y1 * z2 * z2z2 % _P256_P
    s2 = y2 * z1 * z1z1 % _P256_P
    if u1 == u2:
        if s1 != s2:
            return (0, 1, 0)
        return _p256_jacobian_double(point)
    h = (u2 - u1) % _P256_P
    i = (2 * h) * (2 * h) % _P256_P
    j = h * i % _P256_P
    r = 2 * (s2 - s1) % _P256_P
    v = u1 * i % _P256_P
    x3 = (r * r - j - 2 * v) % _P256_P
    y3 = (r * (v - x3) - 2 * s1 * j) % _P256_P
    z3 = ((z1 + z2) * (z1 + z2) - z1z1 - z2z2) * h % _P256_P
    return (x3, y3, z3)


def _p256_on_curve(x, y):
    return 0 <= x < _P256_P and 0 <= y < _P256_P and \
        (y * y - (x * x * x + _P256_A * x + _P256_B)) % _P256_P == 0


def ecdsa_p256_public_key(private_key):
    """(x, y) for a P-256 private scalar. Test-support helper."""
    if not isinstance(private_key, int) or not 1 <= private_key < _P256_N:
        raise WebAuthnError("invalid_key",
                            "P-256 private key out of range")
    return _p256_mul(private_key, _P256_G)


def _der_encode_ecdsa(r, s):
    def integer(value):
        raw = value.to_bytes((value.bit_length() + 7) // 8 or 1, "big")
        if raw[0] & 0x80:
            raw = b"\x00" + raw
        return b"\x02" + bytes([len(raw)]) + raw
    body = integer(r) + integer(s)
    return b"\x30" + bytes([len(body)]) + body


def _der_decode_ecdsa(signature):
    """Strict DER ECDSA-Sig-Value -> (r, s); anything loose is refused."""
    def fail():
        raise WebAuthnError("signature_invalid",
                            "ES256 signature is not strict DER")
    if not isinstance(signature, (bytes, bytearray)) \
            or len(signature) < 8 or len(signature) > 72:
        fail()
    signature = bytes(signature)
    if signature[0] != 0x30 or signature[1] != len(signature) - 2:
        fail()
    pos = 2
    values = []
    for _ in range(2):
        if pos + 2 > len(signature) or signature[pos] != 0x02:
            fail()
        length = signature[pos + 1]
        if length == 0 or length > 33 or pos + 2 + length > len(signature):
            fail()
        raw = signature[pos + 2:pos + 2 + length]
        if raw[0] & 0x80:  # negative
            fail()
        if length > 1 and raw[0] == 0 and not raw[1] & 0x80:
            fail()  # non-minimal leading zero
        values.append(int.from_bytes(raw, "big"))
        pos += 2 + length
    if pos != len(signature):
        fail()
    r, s = values
    if not (1 <= r < _P256_N and 1 <= s < _P256_N):
        fail()
    return r, s


def _rfc6979_k(private_key, digest):
    """Deterministic ECDSA nonce (RFC 6979, HMAC-SHA256, P-256)."""
    bx = private_key.to_bytes(32, "big")
    bh = (int.from_bytes(digest, "big") % _P256_N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    for suffix in (b"\x00", b"\x01"):
        k = hmac.new(k, v + suffix + bx + bh, hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        candidate = int.from_bytes(v, "big")
        if 1 <= candidate < _P256_N:
            return candidate
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def ecdsa_p256_sign(private_key, message):
    """DER ES256 signature over SHA-256(message). **Test support only**
    (pure Python, not constant-time; never custody a production key
    this way). Deterministic k per RFC 6979."""
    ecdsa_p256_public_key(private_key)  # range check
    digest = hashlib.sha256(bytes(message)).digest()
    z = int.from_bytes(digest, "big")
    nonce = _rfc6979_k(private_key, digest)
    r = _p256_mul(nonce, _P256_G)[0] % _P256_N
    s = pow(nonce, -1, _P256_N) * (z + r * private_key) % _P256_N
    if r == 0 or s == 0:  # astronomically unlikely; refuse, don't loop
        raise WebAuthnError("signature_invalid", "degenerate ECDSA nonce")
    return _der_encode_ecdsa(r, s)


def verify_es256(public_xy, message, signature):
    """True iff DER ``signature`` verifies for P-256 key ``(x, y)``
    (ints or 32-byte strings) over SHA-256(message)."""
    try:
        x, y = public_xy
        x = int.from_bytes(x, "big") if isinstance(x, (bytes, bytearray)) else x
        y = int.from_bytes(y, "big") if isinstance(y, (bytes, bytearray)) else y
        if not (isinstance(x, int) and isinstance(y, int)
                and _p256_on_curve(x, y)):
            return False
        r, s = _der_decode_ecdsa(signature)
    except (WebAuthnError, TypeError, ValueError):
        return False
    z = int.from_bytes(hashlib.sha256(bytes(message)).digest(), "big")
    w = pow(s, -1, _P256_N)
    point = _p256_add(_p256_mul(z * w % _P256_N, _P256_G),
                      _p256_mul(r * w % _P256_N, (x, y)))
    return point is not None and point[0] % _P256_N == r


# Ed25519 (RFC 8032)
_ED_Q = 2 ** 255 - 19
_ED_L = 2 ** 252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, -1, _ED_Q)) % _ED_Q
_ED_I = pow(2, (_ED_Q - 1) // 4, _ED_Q)


def _ed_xrecover(y):
    xx = (y * y - 1) * pow(_ED_D * y * y + 1, -1, _ED_Q) % _ED_Q
    x = pow(xx, (_ED_Q + 3) // 8, _ED_Q)
    if (x * x - xx) % _ED_Q != 0:
        x = x * _ED_I % _ED_Q
    if (x * x - xx) % _ED_Q != 0:
        return None
    if x % 2 != 0:
        x = _ED_Q - x
    return x


_ED_BY = 4 * pow(5, -1, _ED_Q) % _ED_Q
_ED_B = (_ed_xrecover(_ED_BY), _ED_BY)
_ED_IDENTITY = (0, 1)


def _ed_add(point, other):
    x1, y1 = point
    x2, y2 = other
    common = _ED_D * x1 * x2 * y1 * y2 % _ED_Q
    x3 = (x1 * y2 + x2 * y1) * pow(1 + common, -1, _ED_Q) % _ED_Q
    y3 = (y1 * y2 + x1 * x2) * pow(1 - common, -1, _ED_Q) % _ED_Q
    return x3, y3


def _ed_to_extended(point):
    x, y = point
    return (x, y, 1, x * y % _ED_Q)


def _ed_add_extended(point, other):
    """Hisil et al. extended-coordinate addition for a = -1; unified
    (doubling is the same formula), no inversions."""
    x1, y1, z1, t1 = point
    x2, y2, z2, t2 = other
    a = (y1 - x1) * (y2 - x2) % _ED_Q
    b = (y1 + x1) * (y2 + x2) % _ED_Q
    c = 2 * _ED_D * t1 * t2 % _ED_Q
    d = 2 * z1 * z2 % _ED_Q
    e, f, g, h = (b - a) % _ED_Q, (d - c) % _ED_Q, \
        (d + c) % _ED_Q, (b + a) % _ED_Q
    return (e * f % _ED_Q, g * h % _ED_Q, f * g % _ED_Q,
            e * h % _ED_Q)


def _ed_mul_extended(scalar, point):
    """Scalar multiplication in extended coordinates. Not
    constant-time: the branch on each scalar bit is data-dependent."""
    result = (0, 1, 1, 0)
    addend = _ed_to_extended(point)
    while scalar:
        if scalar & 1:
            result = _ed_add_extended(result, addend)
        addend = _ed_add_extended(addend, addend)
        scalar >>= 1
    return result


def _ed_from_extended(point):
    x, y, z, _t = point
    z_inv = pow(z, -1, _ED_Q)
    return (x * z_inv % _ED_Q, y * z_inv % _ED_Q)


def _ed_mul(scalar, point):
    return _ed_from_extended(_ed_mul_extended(scalar, point))


def _ed_extended_equal(point, other):
    x1, y1, z1, _ = point
    x2, y2, z2, _ = other
    return (x1 * z2 - x2 * z1) % _ED_Q == 0 \
        and (y1 * z2 - y2 * z1) % _ED_Q == 0


def _ed_encode_point(point):
    x, y = point
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _ed_decode_point(raw):
    """Strict point decode: canonical y, valid x, no small order."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) != 32:
        return None
    raw = bytes(raw)
    bits = int.from_bytes(raw, "little")
    sign, y = bits >> 255, bits & ((1 << 255) - 1)
    if y >= _ED_Q:
        return None
    x = _ed_xrecover(y)
    if x is None or (x == 0 and sign == 1):
        return None
    if (x & 1) != sign:
        x = _ED_Q - x
    point = (x, y)
    if _ed_encode_point(point) != raw:
        return None
    if _ed_mul(8, point) == _ED_IDENTITY:  # small-order point
        return None
    return point


def _ed_expand_seed(seed):
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise WebAuthnError("invalid_key",
                            "Ed25519 seed must be exactly 32 bytes")
    digest = hashlib.sha512(bytes(seed)).digest()
    clamped = bytearray(digest[:32])
    clamped[0] &= 248
    clamped[31] &= 63
    clamped[31] |= 64
    return int.from_bytes(clamped, "little"), digest[32:]


def ed25519_public_key(seed):
    """32-byte public key for a 32-byte seed (RFC 8032)."""
    scalar, _ = _ed_expand_seed(seed)
    return _ed_encode_point(_ed_mul(scalar, _ED_B))


def ed25519_sign(seed, message):
    """64-byte Ed25519 signature (RFC 8032). Pure Python, **not
    constant-time**; node/test use only, see module docstring."""
    scalar, prefix = _ed_expand_seed(seed)
    message = bytes(message)
    public = _ed_encode_point(_ed_mul(scalar, _ED_B))
    nonce = int.from_bytes(
        hashlib.sha512(prefix + message).digest(), "little") % _ED_L
    r_encoded = _ed_encode_point(_ed_mul(nonce, _ED_B))
    challenge = int.from_bytes(hashlib.sha512(
        r_encoded + public + message).digest(), "little") % _ED_L
    s = (nonce + challenge * scalar) % _ED_L
    return r_encoded + s.to_bytes(32, "little")


def ed25519_verify(public_key, message, signature):
    """True iff the RFC 8032 signature verifies. Rejects non-canonical
    or small-order points and S >= L (malleability)."""
    if not isinstance(signature, (bytes, bytearray)) \
            or len(signature) != 64:
        return False
    signature = bytes(signature)
    public_point = _ed_decode_point(public_key)
    r_point = _ed_decode_point(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if public_point is None or r_point is None or s >= _ED_L:
        return False
    challenge = int.from_bytes(hashlib.sha512(
        signature[:32] + bytes(public_key) + bytes(message)).digest(),
        "little") % _ED_L
    return _ed_extended_equal(
        _ed_mul_extended(s, _ED_B),
        _ed_add_extended(_ed_to_extended(r_point),
                         _ed_mul_extended(challenge, public_point)))


verify_eddsa = ed25519_verify

# RS256: RSASSA-PKCS1-v1_5 with SHA-256 (DigestInfo prefix, RFC 8017)
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex(
    "3031300d060960864801650304020105000420")


def verify_rs256(modulus, exponent, message, signature):
    """True iff ``signature`` is a valid RS256 signature. Strict:
    exact modulus length, representative in range, exact EMSA block
    (0x00 0x01 FF..FF 0x00 DigestInfo||H) with >= 8 padding bytes."""
    if not (isinstance(modulus, int) and isinstance(exponent, int)
            and modulus > 0 and exponent >= 3 and exponent % 2 == 1):
        return False
    if not isinstance(signature, (bytes, bytearray)):
        return False
    size = (modulus.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    representative = int.from_bytes(signature, "big")
    if representative >= modulus:
        return False
    encoded = pow(representative, exponent, modulus).to_bytes(size, "big")
    tail = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(
        bytes(message)).digest()
    if size < len(tail) + 11:
        return False
    expected = b"\x00\x01" + b"\xff" * (size - len(tail) - 3) \
        + b"\x00" + tail
    return hmac.compare_digest(encoded, expected)


# ----------------------------------------------------------------------
# COSE_Key
# ----------------------------------------------------------------------

def parse_cose_key(key, *, min_rsa_bits=2048):
    """Parse/validate a COSE_Key (decoded CBOR map or raw CBOR bytes).

    Returns a normalised dict: ``{kty, alg, alg_name, crv, kid, x, y}``
    for EC2, ``{..., x}`` for OKP, ``{..., n, e}`` (ints) for RSA.
    Private parameters, algorithm/curve mismatches, off-curve points
    and (by default) RSA moduli under 2048 bits are refused.
    """
    if isinstance(key, (bytes, bytearray)):
        key = decode_cbor(bytes(key))
    if not isinstance(key, dict):
        raise WebAuthnError("cose_key_invalid", "COSE_Key must be a map")
    kty, alg = key.get(1), key.get(3)
    if not isinstance(kty, int) or isinstance(kty, bool) \
            or not isinstance(alg, int) or isinstance(alg, bool):
        raise WebAuthnError(
            "cose_key_invalid",
            "COSE_Key needs integer kty (1) and alg (3)")
    kid = key.get(2)
    if kid is not None and not isinstance(kid, bytes):
        raise WebAuthnError("cose_key_invalid", "COSE kid (2) must be bytes")
    base = {"kty": kty, "alg": alg, "alg_name": _ALG_NAMES.get(alg),
            "kid": kid}
    if kty == 2:  # EC2
        if alg != ALG_ES256 or key.get(-1) != 1:
            raise WebAuthnError(
                "cose_key_invalid",
                "EC2 credential key must be alg ES256 (-7) on P-256 "
                "(crv 1)")
        if -4 in key:
            raise WebAuthnError("cose_key_private",
                                "COSE_Key carries a private parameter")
        x, y = key.get(-2), key.get(-3)
        if not (isinstance(x, bytes) and len(x) == 32
                and isinstance(y, bytes) and len(y) == 32):
            raise WebAuthnError("cose_key_invalid",
                                "EC2 x (-2) and y (-3) must be 32 bytes")
        if not _p256_on_curve(int.from_bytes(x, "big"),
                              int.from_bytes(y, "big")):
            raise WebAuthnError("cose_key_invalid",
                                "EC2 point is not on P-256")
        return {**base, "crv": 1, "x": x, "y": y}
    if kty == 1:  # OKP
        if alg != ALG_EDDSA or key.get(-1) != 6:
            raise WebAuthnError(
                "cose_key_invalid",
                "OKP credential key must be alg EdDSA (-8) on Ed25519 "
                "(crv 6)")
        if -4 in key:
            raise WebAuthnError("cose_key_private",
                                "COSE_Key carries a private parameter")
        x = key.get(-2)
        if not (isinstance(x, bytes) and len(x) == 32):
            raise WebAuthnError("cose_key_invalid",
                                "OKP x (-2) must be 32 bytes")
        if _ed_decode_point(x) is None:
            raise WebAuthnError("cose_key_invalid",
                                "OKP x is not a valid Ed25519 point")
        return {**base, "crv": 6, "x": x}
    if kty == 3:  # RSA
        if alg != ALG_RS256:
            raise WebAuthnError("cose_key_invalid",
                                "RSA credential key must be alg RS256 (-257)")
        if any(label in key for label in (-3, -4, -5, -6, -7, -8)):
            raise WebAuthnError("cose_key_private",
                                "COSE_Key carries a private parameter")
        n_raw, e_raw = key.get(-1), key.get(-2)
        if not (isinstance(n_raw, bytes) and n_raw
                and isinstance(e_raw, bytes) and e_raw):
            raise WebAuthnError("cose_key_invalid",
                                "RSA n (-1) and e (-2) must be bytes")
        if n_raw[0] == 0 or e_raw[0] == 0:
            raise WebAuthnError(
                "cose_key_invalid",
                "RSA n/e must be minimal big-endian (no leading zero)")
        modulus = int.from_bytes(n_raw, "big")
        exponent = int.from_bytes(e_raw, "big")
        if modulus % 2 == 0 or exponent < 3 or exponent % 2 == 0:
            raise WebAuthnError("cose_key_invalid",
                                "RSA modulus/exponent must be odd, e >= 3")
        if modulus.bit_length() < min_rsa_bits:
            raise WebAuthnError(
                "cose_key_weak",
                f"RSA modulus is {modulus.bit_length()} bits; "
                f"minimum is {min_rsa_bits}")
        return {**base, "n": modulus, "e": exponent,
                "n_bytes": n_raw, "e_bytes": e_raw}
    raise WebAuthnError("cose_key_invalid",
                        f"unsupported COSE kty {kty!r} (want EC2/OKP/RSA)")


def verify_cose_signature(cose_key, message, signature, *,
                          min_rsa_bits=2048):
    """Verify ``signature`` over ``message`` with a COSE_Key (map,
    raw CBOR bytes, or an already-parsed :func:`parse_cose_key` dict)."""
    if isinstance(cose_key, dict) and "alg_name" in cose_key \
            and isinstance(cose_key.get("alg"), int):
        parsed = cose_key
    else:
        parsed = parse_cose_key(cose_key, min_rsa_bits=min_rsa_bits)
    if parsed["alg"] == ALG_ES256:
        return verify_es256((parsed["x"], parsed["y"]), message, signature)
    if parsed["alg"] == ALG_EDDSA:
        return ed25519_verify(parsed["x"], message, signature)
    if parsed["alg"] == ALG_RS256:
        if parsed["n"].bit_length() < min_rsa_bits:
            return False
        return verify_rs256(parsed["n"], parsed["e"], message, signature)
    return False


# ----------------------------------------------------------------------
# authenticatorData / clientDataJSON / attestationObject
# ----------------------------------------------------------------------

_FLAG_UP, _FLAG_UV, _FLAG_BE, _FLAG_BS, _FLAG_AT, _FLAG_ED = \
    0x01, 0x04, 0x08, 0x10, 0x40, 0x80
_FLAG_RESERVED = 0x02 | 0x20


def parse_authenticator_data(data, *, min_rsa_bits=2048):
    """Parse authenticatorData bytes exactly (no trailing bytes).

    Returns rp_id_hash/flags/sign_count plus, when AT is set, aaguid,
    credential_id, the parsed ``cose_key`` and its raw CBOR bytes;
    when ED is set, the ``extensions`` map.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise WebAuthnError("auth_data_invalid",
                            "authenticatorData must be bytes")
    data = bytes(data)
    if len(data) < 37:
        raise WebAuthnError("auth_data_invalid",
                            "authenticatorData is shorter than 37 bytes")
    flags_byte = data[32]
    if flags_byte & _FLAG_RESERVED:
        raise WebAuthnError("auth_data_invalid",
                            "authenticatorData sets reserved flag bits")
    flags = {
        "user_present": bool(flags_byte & _FLAG_UP),
        "user_verified": bool(flags_byte & _FLAG_UV),
        "backup_eligible": bool(flags_byte & _FLAG_BE),
        "backed_up": bool(flags_byte & _FLAG_BS),
        "attested_credential_data": bool(flags_byte & _FLAG_AT),
        "extensions": bool(flags_byte & _FLAG_ED),
    }
    if flags["backed_up"] and not flags["backup_eligible"]:
        raise WebAuthnError(
            "auth_data_invalid",
            "backed-up (BS) without backup-eligible (BE) is invalid")
    result = {
        "rp_id_hash": data[:32],
        "flags": flags,
        "flags_byte": flags_byte,
        "sign_count": struct.unpack(">I", data[33:37])[0],
        "aaguid": None, "credential_id": None,
        "cose_key": None, "credential_public_key_cbor": None,
        "extensions": None,
    }
    pos = 37
    if flags["attested_credential_data"]:
        if len(data) < pos + 18:
            raise WebAuthnError("auth_data_invalid",
                                "attested credential data is truncated")
        result["aaguid"] = data[pos:pos + 16]
        cred_len = struct.unpack(">H", data[pos + 16:pos + 18])[0]
        pos += 18
        if cred_len == 0 or cred_len > 1023 \
                or pos + cred_len > len(data):
            raise WebAuthnError("auth_data_invalid",
                                "credential id length is invalid")
        result["credential_id"] = data[pos:pos + cred_len]
        pos += cred_len
        cose_map, consumed = decode_cbor_prefix(data[pos:])
        result["credential_public_key_cbor"] = data[pos:pos + consumed]
        result["cose_key"] = parse_cose_key(
            cose_map, min_rsa_bits=min_rsa_bits)
        pos += consumed
    if flags["extensions"]:
        extensions, consumed = decode_cbor_prefix(data[pos:])
        if not isinstance(extensions, dict):
            raise WebAuthnError("auth_data_invalid",
                                "authenticator extensions must be a map")
        result["extensions"] = extensions
        pos += consumed
    if pos != len(data):
        raise WebAuthnError(
            "auth_data_invalid",
            f"{len(data) - pos} trailing byte(s) in authenticatorData")
    return result


def _challenge_bytes(expected_challenge):
    if isinstance(expected_challenge, (bytes, bytearray)):
        return bytes(expected_challenge)
    return b64url_decode(expected_challenge)


def parse_client_data_json(data, *, expected_type, expected_challenge,
                           allowed_origins, allow_cross_origin=False):
    """Validate clientDataJSON against type/challenge/origin policy.

    ``allowed_origins`` is a required non-empty allowlist of exact
    serialized origins (``"https://example.com"``). The challenge is
    compared with ``hmac.compare_digest`` after base64url decoding.
    """
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not isinstance(data, (bytes, bytearray)):
        raise WebAuthnError("client_data_invalid",
                            "clientDataJSON must be bytes")
    if not allowed_origins:
        raise WebAuthnError(
            "origin_not_allowed",
            "an explicit origin allowlist is required; refusing to "
            "accept any origin")

    def no_duplicates(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise WebAuthnError(
                    "client_data_invalid",
                    f"duplicate key {key!r} in clientDataJSON")
            obj[key] = value
        return obj

    try:
        parsed = json.loads(bytes(data).decode("utf-8"),
                            object_pairs_hook=no_duplicates)
    except WebAuthnError:
        raise
    except (UnicodeDecodeError, ValueError):
        raise WebAuthnError("client_data_invalid",
                            "clientDataJSON is not valid UTF-8 JSON")
    if not isinstance(parsed, dict):
        raise WebAuthnError("client_data_invalid",
                            "clientDataJSON must be a JSON object")
    if parsed.get("type") != expected_type:
        raise WebAuthnError(
            "client_data_type_mismatch",
            f"clientData type {parsed.get('type')!r} != "
            f"{expected_type!r}", actual=parsed.get("type"))
    challenge = parsed.get("challenge")
    if not isinstance(challenge, str):
        raise WebAuthnError("challenge_mismatch",
                            "clientDataJSON carries no challenge string")
    try:
        presented = b64url_decode(challenge)
    except WebAuthnError:
        raise WebAuthnError("challenge_mismatch",
                            "clientData challenge is not base64url")
    if not hmac.compare_digest(presented,
                               _challenge_bytes(expected_challenge)):
        raise WebAuthnError("challenge_mismatch",
                            "clientData challenge does not match the "
                            "issued challenge")
    origin = parsed.get("origin")
    if origin not in allowed_origins:
        raise WebAuthnError("origin_not_allowed",
                            f"origin {origin!r} is not in the allowlist",
                            origin=origin)
    cross_origin = parsed.get("crossOrigin", False)
    if not isinstance(cross_origin, bool):
        raise WebAuthnError("client_data_invalid",
                            "crossOrigin must be a boolean")
    if cross_origin and not allow_cross_origin:
        raise WebAuthnError("cross_origin_not_allowed",
                            "cross-origin WebAuthn ceremony refused")
    return {"type": parsed["type"], "challenge": challenge,
            "origin": origin, "cross_origin": cross_origin,
            "raw": parsed}


def parse_attestation_object(data, *, min_rsa_bits=2048):
    """Parse an attestationObject: ``{fmt, authData, attStmt}``.

    Only ``fmt="none"`` (empty attStmt) and packed self-attestation
    shape (``{alg, sig}``, no ``x5c``) are accepted; anything needing a
    trust chain is refused as ``attestation_unsupported`` -- see the
    module docstring's honest limits.
    """
    decoded = decode_cbor(data)
    if not isinstance(decoded, dict):
        raise WebAuthnError("attestation_invalid",
                            "attestationObject must be a CBOR map")
    fmt, auth_data, att_stmt = (decoded.get("fmt"),
                                decoded.get("authData"),
                                decoded.get("attStmt"))
    if not isinstance(fmt, str) or not isinstance(auth_data, bytes) \
            or not isinstance(att_stmt, dict):
        raise WebAuthnError(
            "attestation_invalid",
            "attestationObject needs fmt (text), authData (bytes) and "
            "attStmt (map)")
    if set(decoded) - {"fmt", "authData", "attStmt"}:
        raise WebAuthnError("attestation_invalid",
                            "attestationObject carries unknown keys")
    parsed_auth = parse_authenticator_data(auth_data,
                                           min_rsa_bits=min_rsa_bits)
    if fmt == "none":
        if att_stmt:
            raise WebAuthnError(
                "attestation_invalid",
                'fmt="none" must carry an empty attStmt')
    elif fmt == "packed":
        if "x5c" in att_stmt or "ecdaaKeyId" in att_stmt:
            raise WebAuthnError(
                "attestation_unsupported",
                "packed attestation with x5c/ECDAA needs a trust "
                "chain/MDS, which this verifier does not implement; "
                "only packed self-attestation is accepted")
        if not isinstance(att_stmt.get("alg"), int) \
                or isinstance(att_stmt.get("alg"), bool) \
                or not isinstance(att_stmt.get("sig"), bytes) \
                or set(att_stmt) - {"alg", "sig"}:
            raise WebAuthnError(
                "attestation_invalid",
                "packed self-attestation attStmt must be {alg, sig}")
    else:
        raise WebAuthnError(
            "attestation_unsupported",
            f"attestation format {fmt!r} is not supported "
            '(only "none" and packed self-attestation)')
    return {"fmt": fmt, "auth_data": parsed_auth,
            "auth_data_raw": auth_data, "att_stmt": att_stmt}


def _check_rp_and_flags(auth, *, rp_id, require_user_verification):
    if not isinstance(rp_id, str) or not rp_id:
        raise WebAuthnError("rp_mismatch", "rp_id must be a non-empty string")
    expected_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    if not hmac.compare_digest(auth["rp_id_hash"], expected_hash):
        raise WebAuthnError("rp_mismatch",
                            "authenticatorData rpIdHash does not match "
                            f"rp_id {rp_id!r}")
    if not auth["flags"]["user_present"]:
        raise WebAuthnError("user_presence_required",
                            "user-presence (UP) flag is not set")
    if require_user_verification and not auth["flags"]["user_verified"]:
        raise WebAuthnError(
            "user_verification_required",
            "policy requires user verification but UV flag is not set")


def verify_registration(attestation_object, client_data_json, *,
                        expected_challenge, allowed_origins, rp_id,
                        person_id, require_user_verification=False,
                        allow_cross_origin=False, min_rsa_bits=2048):
    """Verify a registration ceremony; return the credential to store.

    The returned dict keeps the field shape of
    ``whole.identity.IdentityStore.register_credential``
    (``credential_id``/``person_id``/``rp_id``/``algorithm``/
    ``public_key`` as hex), with ``algorithm`` now a real COSE name
    (``ES256``/``EdDSA``/``RS256``) and ``public_key`` the hex of the
    credential's COSE_Key CBOR -- the coordinator must relax the
    legacy ``HMAC-SHA256-TEST-ONLY`` algorithm check to accept it.
    Extra fields carry the parsed key, sign count and backup flags.
    """
    if not isinstance(person_id, str) or not person_id.strip():
        raise WebAuthnError("invalid_identity",
                            "person_id must be a non-empty string")
    parse_client_data_json(
        client_data_json, expected_type="webauthn.create",
        expected_challenge=expected_challenge,
        allowed_origins=allowed_origins,
        allow_cross_origin=allow_cross_origin)
    attestation = parse_attestation_object(
        attestation_object, min_rsa_bits=min_rsa_bits)
    auth = attestation["auth_data"]
    _check_rp_and_flags(auth, rp_id=rp_id,
                        require_user_verification=
                        require_user_verification)
    if not auth["flags"]["attested_credential_data"] \
            or auth["credential_id"] is None or auth["cose_key"] is None:
        raise WebAuthnError(
            "attestation_invalid",
            "registration authData carries no attested credential data")
    if attestation["fmt"] == "packed":
        att_stmt = attestation["att_stmt"]
        if att_stmt["alg"] != auth["cose_key"]["alg"]:
            raise WebAuthnError(
                "attestation_invalid",
                "packed attStmt alg does not match the credential key alg")
        signed = attestation["auth_data_raw"] + hashlib.sha256(
            bytes(client_data_json) if isinstance(
                client_data_json, (bytes, bytearray))
            else client_data_json.encode("utf-8")).digest()
        if not verify_cose_signature(auth["cose_key"], signed,
                                     att_stmt["sig"],
                                     min_rsa_bits=min_rsa_bits):
            raise WebAuthnError(
                "attestation_signature_invalid",
                "packed self-attestation signature does not verify")
    cose = auth["cose_key"]
    credential_id = b64url_encode(auth["credential_id"])
    return {
        "credential_id": credential_id,
        "credential_id_b64url": credential_id,
        "person_id": person_id,
        "rp_id": rp_id,
        "algorithm": cose["alg_name"],
        "cose_alg": cose["alg"],
        "kty": cose["kty"],
        "public_key": auth["credential_public_key_cbor"].hex(),
        "public_key_cbor_b64url": b64url_encode(
            auth["credential_public_key_cbor"]),
        "cose_key": cose,
        "sign_count": auth["sign_count"],
        "aaguid": auth["aaguid"].hex() if auth["aaguid"] else None,
        "attestation_fmt": attestation["fmt"],
        "user_verified": auth["flags"]["user_verified"],
        "backup_eligible": auth["flags"]["backup_eligible"],
        "backed_up": auth["flags"]["backed_up"],
        "transports": [],
    }


def _credential_cose_key(credential, min_rsa_bits):
    if isinstance(credential, (bytes, bytearray)):
        return parse_cose_key(bytes(credential),
                              min_rsa_bits=min_rsa_bits)
    if not isinstance(credential, dict):
        raise WebAuthnError("credential_invalid",
                            "credential must be a dict or COSE_Key bytes")
    if credential.get("algorithm") == _LEGACY_ALGORITHM:
        raise WebAuthnError(
            "credential_legacy",
            "legacy HMAC test credential presented to the WebAuthn "
            "verifier; it is not a passkey (see legacy_mode_policy)")
    if isinstance(credential.get("cose_key"), dict):
        parsed = credential["cose_key"]
        if "alg_name" in parsed:
            return parsed
        return parse_cose_key(parsed, min_rsa_bits=min_rsa_bits)
    if credential.get("public_key_cbor_b64url"):
        return parse_cose_key(
            b64url_decode(credential["public_key_cbor_b64url"]),
            min_rsa_bits=min_rsa_bits)
    public_key = credential.get("public_key")
    if isinstance(public_key, str):
        try:
            raw = bytes.fromhex(public_key)
        except ValueError:
            raise WebAuthnError("credential_invalid",
                                "stored public_key is not hex COSE_Key CBOR")
        return parse_cose_key(raw, min_rsa_bits=min_rsa_bits)
    if 1 in credential and 3 in credential:  # bare COSE_Key map
        return parse_cose_key(credential, min_rsa_bits=min_rsa_bits)
    raise WebAuthnError("credential_invalid",
                        "credential carries no COSE public key")


def verify_assertion(authenticator_data, client_data_json, signature,
                     credential, *, expected_challenge, allowed_origins,
                     rp_id=None, require_user_verification=False,
                     allow_cross_origin=False, stored_sign_count=None,
                     min_rsa_bits=2048):
    """Verify a ``webauthn.get`` assertion against a stored credential.

    Pure: returns the verdict including the new ``sign_count``; the
    caller persists it (and only on success). Clone detection: when
    either count is non-zero the presented count must strictly exceed
    ``stored_sign_count`` (authenticators that always report 0 are
    tolerated only while the stored count is also 0). ``rp_id``
    defaults to the credential's stored ``rp_id``.
    """
    if rp_id is None and isinstance(credential, dict):
        rp_id = credential.get("rp_id")
    if stored_sign_count is None and isinstance(credential, dict):
        stored_sign_count = credential.get("sign_count", 0)
    if not isinstance(stored_sign_count, int) \
            or isinstance(stored_sign_count, bool) \
            or stored_sign_count < 0:
        raise WebAuthnError("sign_count_invalid",
                            "stored_sign_count must be a non-negative int")
    parse_client_data_json(
        client_data_json, expected_type="webauthn.get",
        expected_challenge=expected_challenge,
        allowed_origins=allowed_origins,
        allow_cross_origin=allow_cross_origin)
    auth = parse_authenticator_data(authenticator_data,
                                    min_rsa_bits=min_rsa_bits)
    _check_rp_and_flags(auth, rp_id=rp_id,
                        require_user_verification=
                        require_user_verification)
    if auth["flags"]["attested_credential_data"]:
        raise WebAuthnError(
            "auth_data_invalid",
            "assertion authData must not carry attested credential data")
    cose = _credential_cose_key(credential, min_rsa_bits)
    client_bytes = bytes(client_data_json) if isinstance(
        client_data_json, (bytes, bytearray)) \
        else client_data_json.encode("utf-8")
    signed = bytes(authenticator_data) + hashlib.sha256(
        client_bytes).digest()
    if not verify_cose_signature(cose, signed, signature,
                                 min_rsa_bits=min_rsa_bits):
        raise WebAuthnError(
            "signature_invalid",
            "assertion signature does not verify (wrong key or "
            "tampered authData/clientDataJSON)")
    new_count = auth["sign_count"]
    if (stored_sign_count or new_count) and new_count <= stored_sign_count:
        raise WebAuthnError(
            "sign_count_regressed",
            "sign count did not increase; possible cloned authenticator",
            stored_sign_count=stored_sign_count, sign_count=new_count)
    credential_id = credential.get("credential_id") \
        if isinstance(credential, dict) else None
    return {
        "ok": True,
        "credential_id": credential_id,
        "person_id": credential.get("person_id")
        if isinstance(credential, dict) else None,
        "auth_method": "webauthn",
        "algorithm": cose["alg_name"],
        "cose_alg": cose["alg"],
        "sign_count": new_count,
        "user_present": auth["flags"]["user_present"],
        "user_verified": auth["flags"]["user_verified"],
        "backup_eligible": auth["flags"]["backup_eligible"],
        "backed_up": auth["flags"]["backed_up"],
        "extensions": auth["extensions"],
    }


# ----------------------------------------------------------------------
# Legacy mode policy
# ----------------------------------------------------------------------

def legacy_mode_policy(*, allow_test_authenticator=False,
                       allow_body_tokens=False, production=True):
    """Decide whether legacy auth shapes may run, and warn loudly.

    The HMAC test authenticator (``whole.identity.TestAuthenticator``)
    and body-carried tokens are **off by default** and only allowed
    behind these explicit flags. Returns a dict the CLI/runtime can
    act on: effective ``allow_*`` booleans, ``production_safe`` and a
    ``warnings`` list to surface verbatim at startup whenever a legacy
    path is enabled (stronger wording in production).
    """
    warnings = []
    if allow_test_authenticator:
        warnings.append(
            "LEGACY AUTH ENABLED: HMAC test authenticator "
            "(HMAC-SHA256-TEST-ONLY) is allowed; its stored material "
            "is signing-equivalent and it is NOT production WebAuthn"
            + (" -- do not expose this to untrusted networks"
               if production else " (local development only)"))
    if allow_body_tokens:
        warnings.append(
            "LEGACY AUTH ENABLED: tokens in request bodies are "
            "allowed (--allow-body-tokens); body tokens leak into "
            "logs and proxies -- prefer Authorization headers"
            + (" -- do not expose this to untrusted networks"
               if production else " (local development only)"))
    return {
        "allow_test_authenticator": bool(allow_test_authenticator),
        "allow_body_tokens": bool(allow_body_tokens),
        "production": bool(production),
        "production_safe": not warnings,
        "warnings": warnings,
    }


def legacy_mode_warnings(**kwargs):
    """Just the warnings list from :func:`legacy_mode_policy`."""
    return legacy_mode_policy(**kwargs)["warnings"]
