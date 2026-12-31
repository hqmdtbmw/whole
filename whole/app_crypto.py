"""Security-debt closure helpers for Whole v0.8 (stdlib only).

Closes, as reusable primitives, three accepted debts from
``benchmark/SECURITY-REVIEW.md``:

- D3: runtime tokens accepted in the JSON request body. Bodies are
  logged by proxies/debuggers far more often than headers, so
  :func:`decide_token_source` is header-only by default and accepts a
  body token only under an explicit legacy flag, with a structured
  refusal otherwise.
- D5: generated apps persist records in ``localStorage`` plaintext and
  need CSP ``'unsafe-inline'``. This module provides (a) a versioned
  AES-256-GCM + PBKDF2-HMAC-SHA256 envelope for encryption at rest,
  with a WebCrypto JS snippet (:data:`WEBCRYPTO_JS`) as the real
  browser path, and (b) :func:`build_csp` with a strict external-asset
  mode (``script-src 'self'``, no ``'unsafe-inline'`` anywhere).
- H12 residual: hosted ``/health`` reported ``node_id``/``state_hash``
  unauthenticated. :func:`build_health_payload` returns exactly
  ``{"status": "ok"}`` to unauthenticated callers; detail is emitted
  only when the caller has already authenticated.

CRYPTO HONESTY -- read before wiring
-------------------------------------
The Python AES-GCM below is a *pure-Python reference implementation*
(FIPS-197 AES + SP 800-38D GCM), proven against NIST test vectors in
``tests/test_v08_security.py`` and cross-checked against WebCrypto.
It is NOT constant-time (table-free but branchy, big-int GHASH) and it
is slow. Use it for interop, tests, and small server-side payloads in
a trusted local process only. The browser path MUST use
:data:`WEBCRYPTO_JS` (``crypto.subtle``, secure context required);
never ship the Python algorithm transliterated into JS.

Encryption at rest does not fix XSS: any script running in the app
origin while the passphrase/plaintext is in memory can read both. It
protects records at rest on a shared/lost device and after "clear site
data" is forgotten -- nothing more. Passphrase loss is data loss;
there is no recovery, rotation, or backup story in v0.8. PBKDF2 is
used because WebCrypto offers nothing stronger (no Argon2/scrypt);
600,000 iterations of HMAC-SHA256 is the OWASP floor at time of
writing, and a weak passphrase is still weak.

COORDINATOR WIRING (this lane owns no other files)
--------------------------------------------------
runtime.py (D3):
  - ``make_server(..., allow_body_tokens=False)`` and the same flag on
    ``serve()`` / CLI ``--allow-body-tokens`` (legacy, default off).
  - Replace ``_person_token``/``_actor_token`` bodies with
    ``decide_token_source(self.headers, body, kind="person"|"actor",
    allow_body_token=allow_body_tokens)``; on ``not decision.accepted``
    reply ``self._fail(decision.status, decision.error["code"],
    decision.error["message"])`` and close the connection as for other
    auth failures. Use ``decision.token`` on success. Note the new
    header ``X-Whole-Token`` for actor tokens (``X-Person-Token``
    already exists); ``Authorization: Bearer`` keeps working, routed
    by the ``whole_person_`` prefix as today.
  - Clients that sent body tokens get 401 ``body_token_not_accepted``
    naming the header to use; enable the legacy flag only to migrate.

generator.py (D5):
  - New options ``asset_mode="external"|"inline"`` (default stays
    ``"inline"`` until external app.js/app.css emission lands, then
    flip the default) and ``encrypt_storage=False``.
  - Emit ``csp_meta_tag(build_csp(asset_mode))`` in ``<head>``; when
    serving over HTTP also send ``csp_header(...)``. External mode is
    only honest once JS/CSS really are separate same-origin files.
  - With ``encrypt_storage``, embed :data:`WEBCRYPTO_JS`, prompt for a
    passphrase at unlock, and store ``JSON.stringify(await
    wholeEncrypt(pass, JSON.stringify(value)))`` instead of plaintext
    in ``save()``; ``load()`` decrypts via ``wholeDecrypt``. Keep the
    passphrase/key in memory only, never in localStorage.

hosted.py (H12 residual):
  - ``/health``: ``payload = build_health_payload(
    authenticated=self._authed() and bool(outer.auth_token),
    node_id=outer.node.node_id, state_hash=outer.node.state_hash(),
    version=__version__, counts={...})``. When no ``auth_token`` is
    configured, detail stays off (there is nothing to authenticate
    against) unless the operator explicitly opts into public detail.
    This changes the public shape from ``{ok, node_id, version,
    state_hash}`` to ``{"status": "ok"}``; convergence probes must
    send the bearer token (or read ``/sync/vector``, already authed).
"""
import base64
import binascii
import hashlib
import hmac
import html
import json
import re
import secrets
from dataclasses import dataclass

__all__ = [
    # token policy
    "TokenDecision", "classify_token", "validate_token_shape",
    "parse_authorization_header", "extract_header_token",
    "decide_token_source", "strip_body_token_fields",
    # CSP
    "build_csp", "csp_header", "csp_meta_tag",
    "csp_allows_unsafe_inline",
    # health
    "build_health_payload", "health_response",
    # crypto envelope
    "ENVELOPE_VERSION", "DEFAULT_PBKDF2_ITERATIONS",
    "encrypt_bytes", "decrypt_bytes", "encrypt_text", "decrypt_text",
    "encrypt_json", "decrypt_json", "envelope_to_json",
    "envelope_from_json", "WEBCRYPTO_JS",
    # v0.9 storage wiring (additions; envelope format unchanged)
    "is_envelope", "make_verifier_envelope", "check_verifier_envelope",
    "rotate_envelope", "generate_recovery_key",
    "normalize_recovery_key", "wrap_passphrase_for_recovery",
    "unwrap_passphrase_with_recovery", "passphrase_strength",
    # reference AES-GCM (test/interop surface)
    "aes_encrypt_block", "aes_gcm_encrypt", "aes_gcm_decrypt",
]

# ---------------------------------------------------------------------------
# 1. Body-token policy (D3)
# ---------------------------------------------------------------------------

PERSON_TOKEN_PREFIX = "whole_person_"
MAX_TOKEN_LENGTH = 512
# Printable ASCII, no whitespace: covers token_urlsafe + prefixes and
# operator-chosen hosted tokens, rejects CRLF/header-injection shapes.
_TOKEN_RE = re.compile(r"^[\x21-\x7e]+$")


def classify_token(token):
    """``"person"`` for ``whole_person_...``, else ``"actor"``."""
    if isinstance(token, str) and token.startswith(PERSON_TOKEN_PREFIX):
        return "person"
    return "actor"


def validate_token_shape(token):
    """Return an error code string, or None if the shape is acceptable.

    Shape only -- this says nothing about whether the token is known,
    expired, or revoked; that stays with TokenStore/identity.
    """
    if not isinstance(token, str):
        return "token_not_a_string"
    if not token:
        return "token_empty"
    if len(token) > MAX_TOKEN_LENGTH:
        return "token_too_long"
    if not _TOKEN_RE.match(token):
        return "token_invalid_characters"
    return None


@dataclass(frozen=True)
class TokenDecision:
    """Outcome of :func:`decide_token_source`. Never echo ``token`` in
    an error response; :meth:`public_dict` is the safe wire shape."""
    accepted: bool
    token: object = None          # str when accepted, else None
    source: object = None         # authorization|x-whole-token|
                                  # x-person-token|body|None
    status: int = 200             # HTTP status the handler should use
    error: object = None          # {"code", "message", ...} or None
    deprecated: bool = False      # True only for legacy body tokens

    def public_dict(self):
        out = {"accepted": self.accepted, "source": self.source,
               "deprecated": self.deprecated}
        if self.error is not None:
            out["error"] = dict(self.error)
        return out


def _refuse(status, code, message, **extra):
    error = {"code": code, "message": message}
    error.update(extra)
    return TokenDecision(False, None, None, status, error, False)


def parse_authorization_header(value):
    """Parse an ``Authorization`` header value.

    Returns ``(token, None)`` on success, ``(None, None)`` when the
    header is absent/empty, ``(None, error_code)`` when present but
    malformed (non-Bearer scheme, empty bearer, embedded whitespace,
    invalid token shape). Fail-closed: a present-but-broken header is
    an error, never silently ignored.
    """
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, "malformed_authorization"
    value = value.strip()
    if not value:
        return None, None
    scheme, sep, rest = value.partition(" ")
    if not sep or scheme.lower() != "bearer":
        return None, "malformed_authorization"
    token = rest.strip()
    if not token or " " in token or "\t" in token:
        return None, "malformed_authorization"
    if validate_token_shape(token) is not None:
        return None, "invalid_token_shape"
    return token, None


def _header_values(headers, name):
    """All values for ``name`` from a mapping or email.message-like
    object (``get_all``), case-insensitively. Returns a list."""
    if headers is None:
        return []
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        values = get_all(name) or []
        return [v for v in values if v is not None]
    if hasattr(headers, "items"):
        return [v for k, v in headers.items()
                if isinstance(k, str) and k.lower() == name.lower()
                and v is not None]
    value = headers.get(name) if hasattr(headers, "get") else None
    return [] if value is None else [value]


def extract_header_token(headers, kind="actor"):
    """Extract a header token for ``kind`` ("actor" or "person").

    Precedence: ``X-Person-Token`` (person) / ``X-Whole-Token``
    (actor), then ``Authorization: Bearer`` routed by prefix (a
    ``whole_person_`` bearer is a person token, anything else an actor
    token -- matching current runtime behaviour). Returns a
    :class:`TokenDecision`; ``accepted=False`` with ``error=None`` and
    ``status=401`` means simply "no header token for this kind".
    Conflicting or duplicated distinct tokens are refused (400)
    rather than guessed between.
    """
    if kind not in ("actor", "person"):
        raise ValueError("kind must be 'actor' or 'person'")
    named = "X-Person-Token" if kind == "person" else "X-Whole-Token"
    found = []  # (source, token)

    for value in _header_values(headers, named):
        token = value.strip() if isinstance(value, str) else value
        if isinstance(token, str) and not token:
            continue
        if validate_token_shape(token) is not None:
            return _refuse(400, "invalid_token_shape",
                           f"{named} header is not a valid token shape")
        found.append((named.lower(), token))

    auth_values = _header_values(headers, "Authorization")
    if len(auth_values) > 1:
        return _refuse(400, "ambiguous_token_sources",
                       "multiple Authorization headers")
    if auth_values:
        token, error = parse_authorization_header(auth_values[0])
        if error is not None:
            return _refuse(400, error,
                           "Authorization header must be "
                           "'Bearer <token>'")
        if token is not None and classify_token(token) == kind:
            found.append(("authorization", token))
        # A bearer of the other kind is not this kind's token; the
        # handler asks for each kind separately, as today.

    distinct = {token for _, token in found}
    if len(distinct) > 1:
        return _refuse(400, "ambiguous_token_sources",
                       "conflicting tokens in headers; send exactly one")
    if not found:
        return TokenDecision(False, None, None, 401, None, False)
    source, token = found[0]
    return TokenDecision(True, token, source, 200, None, False)


def decide_token_source(headers, body=None, *, kind="actor",
                        allow_body_token=False, body_field=None):
    """Decide where a request's token may come from (D3 policy).

    Header-only by default. A body token (``person_token`` for person,
    ``token`` for actor, overridable via ``body_field``) is accepted
    only when ``allow_body_token=True`` (explicit legacy migration
    flag), and then flagged ``deprecated=True`` so handlers can log/
    metric its use. Otherwise a body-only token gets a structured
    401 ``body_token_not_accepted`` naming the header to use instead.
    A header token that disagrees with a body token is a 400
    conflict -- never pick one silently. Token values are never
    copied into error messages.
    """
    if kind not in ("actor", "person"):
        raise ValueError("kind must be 'actor' or 'person'")
    field = body_field or ("person_token" if kind == "person" else "token")
    header_decision = extract_header_token(headers, kind)
    if header_decision.error is not None:
        return header_decision

    body_token = body.get(field) if isinstance(body, dict) else None
    has_body_token = body_token is not None and body_token != ""

    if header_decision.accepted:
        if has_body_token and body_token != header_decision.token:
            return _refuse(400, "ambiguous_token_sources",
                           "header and body tokens differ; send the "
                           "token in a header only")
        return header_decision

    if not has_body_token:
        return TokenDecision(False, None, None, 401, {
            "code": "token_required",
            "message": "send the token in a header "
                       f"({'X-Person-Token' if kind == 'person' else 'X-Whole-Token'}"
                       " or Authorization: Bearer <token>)",
        }, False)

    if validate_token_shape(body_token) is not None:
        return _refuse(400, "invalid_token_shape",
                       f"body field {field!r} is not a valid token shape")
    if classify_token(body_token) != kind:
        # e.g. a person token in the actor field: not this kind.
        return _refuse(401, "token_required",
                       f"body field {field!r} does not hold a "
                       f"{kind} token")
    if not allow_body_token:
        return _refuse(
            401, "body_token_not_accepted",
            "tokens in the request body are not accepted; send the "
            f"token in the {'X-Person-Token' if kind == 'person' else 'X-Whole-Token'}"
            " header or as Authorization: Bearer <token>",
            body_field=field)
    return TokenDecision(True, body_token, "body", 200, None, True)


def strip_body_token_fields(body):
    """Copy of ``body`` without token fields, for audit/input logging."""
    if not isinstance(body, dict):
        return body
    return {k: v for k, v in body.items()
            if k not in ("token", "person_token")}

# ---------------------------------------------------------------------------
# 2. CSP generation for generated apps (D5)
# ---------------------------------------------------------------------------

# A source expression we are willing to emit: 'self'/'none', a scheme
# source (data:/blob: -- caller restricts which directive), or an
# https origin with optional port/path-free host. Anything with ';',
# quotes, whitespace, '*', or a keyword like 'unsafe-inline' is refused
# here so options can never smuggle a weaker policy in.
_CSP_SOURCE_RE = re.compile(
    r"^('self'|'none'|data:|blob:|https://[A-Za-z0-9.-]+(?::\d{1,5})?)$")
_CSP_DIRECTIVE_RE = re.compile(r"^[a-z][a-z0-9-]*$")


def _validate_csp_sources(directive, sources, *, allow_data_blob=False):
    out = []
    for source in sources or ():
        if not isinstance(source, str) or not _CSP_SOURCE_RE.match(source):
            raise ValueError(
                f"invalid CSP source for {directive}: {source!r} "
                "(allowed: 'self', 'none', https://host[:port]"
                + (", data:, blob:" if allow_data_blob else "") + ")")
        if source in ("data:", "blob:") and not allow_data_blob:
            raise ValueError(
                f"{source} is not allowed in {directive}")
        if source not in out:
            out.append(source)
    return out


def build_csp(mode="external", *, connect_src=(), img_src=(),
              font_src=(), extra_directives=None):
    """Build a Content-Security-Policy for a generated app.

    ``mode="external"`` (strict, the D5 fix): JS/CSS are separate
    same-origin files, so ``script-src 'self'`` and
    ``style-src 'self'`` with NO ``'unsafe-inline'`` and no
    ``'unsafe-eval'`` anywhere; ``default-src 'none'`` denies the rest
    by default. Only honest once the generator really emits external
    assets -- inline script under this policy simply will not run.

    ``mode="inline"`` (legacy single-file apps): adds
    ``'unsafe-inline'`` to script/style only, matching today's
    ``security.APP_HEADERS`` shape. Everything else stays locked down.

    ``connect_src``/``img_src``/``font_src`` add validated extra
    sources (https origins; data:/blob: for img/font only).
    ``extra_directives`` maps directive -> sources, validated the same
    way; it cannot override a directive this function sets, and in
    external mode it cannot introduce 'unsafe-inline'/'unsafe-eval'
    (the source allowlist rejects them in every mode).
    """
    if mode not in ("external", "inline"):
        raise ValueError("mode must be 'external' or 'inline'")
    directives = [
        ("default-src", ["'none'"]),
        ("script-src", ["'self'"] + (["'unsafe-inline'"]
                                     if mode == "inline" else [])),
        ("style-src", ["'self'"] + (["'unsafe-inline'"]
                                    if mode == "inline" else [])),
        ("img-src", ["'self'", "data:"] + _validate_csp_sources(
            "img-src", img_src, allow_data_blob=True)),
        ("font-src", ["'self'"] + _validate_csp_sources(
            "font-src", font_src, allow_data_blob=True)),
        ("connect-src", ["'self'"] + _validate_csp_sources(
            "connect-src", connect_src)),
        ("worker-src", ["'self'"]),
        ("manifest-src", ["'self'"]),
        ("base-uri", ["'none'"]),
        ("form-action", ["'self'"]),
        ("frame-ancestors", ["'none'"]),
        ("object-src", ["'none'"]),
    ]
    seen = {name for name, _ in directives}
    for name, sources in (extra_directives or {}).items():
        if not isinstance(name, str) or not _CSP_DIRECTIVE_RE.match(name):
            raise ValueError(f"invalid CSP directive name: {name!r}")
        if name in seen:
            raise ValueError(
                f"extra_directives may not override {name}; use the "
                "dedicated option or change mode")
        validated = _validate_csp_sources(name, sources)
        if not validated:
            raise ValueError(f"extra directive {name} has no sources")
        directives.append((name, validated))
        seen.add(name)
    return "; ".join(f"{name} {' '.join(sources)}"
                     for name, sources in directives)


def csp_allows_unsafe_inline(policy):
    return "'unsafe-inline'" in str(policy)


def csp_header(policy):
    """``("Content-Security-Policy", policy)`` for HTTP responses."""
    if not isinstance(policy, str) or not policy or \
            any(ord(c) < 32 or ord(c) == 127 for c in policy):
        raise ValueError("policy must be a non-empty header-safe string")
    return ("Content-Security-Policy", policy)


def csp_meta_tag(policy):
    """``<meta http-equiv="Content-Security-Policy" ...>`` form.

    Note: browsers ignore ``frame-ancestors`` (and ``report-uri`` /
    ``sandbox``) in meta-delivered CSP, so it is stripped here to
    avoid console noise -- send the header form too when the app is
    served over HTTP if framing protection matters.
    """
    name, value = csp_header(policy)
    parts = [p.strip() for p in value.split(";") if p.strip()]
    parts = [p for p in parts
             if not p.startswith(("frame-ancestors", "report-uri",
                                  "sandbox"))]
    content = html.escape("; ".join(parts), quote=True)
    return (f'<meta http-equiv="{name}" content="{content}">')


# ---------------------------------------------------------------------------
# 3. Authenticated health detail (H12 residual)
# ---------------------------------------------------------------------------

_HEALTH_STATUSES = ("ok", "degraded", "down")


def build_health_payload(authenticated=False, *, status="ok",
                         node_id=None, state_hash=None, version=None,
                         counts=None):
    """Health payload with constant shape per audience.

    Unauthenticated: exactly ``{"status": <status>}`` -- no node id,
    no state hash, no version, no counts, whatever was passed in.
    Authenticated (``authenticated is True``; truthy non-bools fail
    closed): the same status plus ``node_id``, ``state_hash``,
    ``version`` and ``counts``, always present (None / {} when the
    caller has no value) so the shape never varies with state.
    Authentication itself is the caller's job (e.g. hosted's bearer
    compare); this function only decides what may be shown.
    """
    if status not in _HEALTH_STATUSES:
        raise ValueError(f"status must be one of {_HEALTH_STATUSES}")
    if authenticated is not True:
        return {"status": status}
    clean_counts = {}
    for key, value in (counts or {}).items():
        if not isinstance(key, str) or not key:
            raise ValueError("counts keys must be non-empty strings")
        if isinstance(value, bool) or not isinstance(value, int) \
                or value < 0:
            raise ValueError(
                f"counts[{key!r}] must be a non-negative int")
        clean_counts[key] = value
    for label, value in (("node_id", node_id),
                         ("state_hash", state_hash),
                         ("version", version)):
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{label} must be a string or None")
    return {"status": status, "node_id": node_id,
            "state_hash": state_hash, "version": version,
            "counts": clean_counts}


def health_response(authenticated=False, **detail):
    """``(status_code, payload, headers)`` for a /health handler.

    200 for ok/degraded (a load balancer should not flap on
    "degraded"), 503 for down. ``Cache-Control: no-store`` always.
    """
    payload = build_health_payload(authenticated, **detail)
    code = 503 if payload["status"] == "down" else 200
    return code, payload, {"Cache-Control": "no-store",
                           "Content-Type": "application/json"}

# ---------------------------------------------------------------------------
# 4. Encryption at rest: AES-256-GCM + PBKDF2 envelope (D5)
#    Pure-Python reference AES/GCM -- see CRYPTO HONESTY in module docs.
# ---------------------------------------------------------------------------

def _gf_mul(a, b):
    """Multiply in GF(2^8) mod x^8+x^4+x^3+x+1 (AES field)."""
    result = 0
    for _ in range(8):
        if b & 1:
            result ^= a
        a = ((a << 1) ^ 0x11B) & 0xFF if a & 0x80 else a << 1
        b >>= 1
    return result


def _build_sbox():
    sbox = []
    for i in range(256):
        inv = 0
        if i:
            inv = 1
            for _ in range(254):       # i^254 = i^-1 in the field
                inv = _gf_mul(inv, i)
        s = inv
        for shift in (1, 2, 3, 4):
            s ^= ((inv << shift) | (inv >> (8 - shift))) & 0xFF
        sbox.append((s ^ 0x63) & 0xFF)
    return tuple(sbox)


_SBOX = _build_sbox()
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _expand_key(key):
    nk = len(key) // 4
    words = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nk + 7)):
        temp = list(words[i - 1])
        if i % nk == 0:
            temp = [_SBOX[temp[1]] ^ _RCON[i // nk - 1],
                    _SBOX[temp[2]], _SBOX[temp[3]], _SBOX[temp[0]]]
        elif nk > 6 and i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        words.append([words[i - nk][j] ^ temp[j] for j in range(4)])
    return words  # round r uses words[4r:4r+4], column-major


def aes_encrypt_block(key, block):
    """Encrypt one 16-byte block with AES-128/192/256 (FIPS-197).

    Reference implementation: correct, not constant-time, not fast.
    """
    if len(key) not in (16, 24, 32):
        raise ValueError("AES key must be 16, 24 or 32 bytes")
    if len(block) != 16:
        raise ValueError("AES block must be 16 bytes")
    words = _expand_key(bytes(key))
    rounds = len(key) // 4 + 6
    state = list(block)

    def add_round_key(rnd):
        for c in range(4):
            for r in range(4):
                state[r + 4 * c] ^= words[4 * rnd + c][r]

    add_round_key(0)
    for rnd in range(1, rounds + 1):
        state[:] = [_SBOX[b] for b in state]                    # SubBytes
        state[:] = [state[r + 4 * ((c + r) % 4)]                # ShiftRows
                    for c in range(4) for r in range(4)]
        # state list above is built column by column; index r+4c holds
        # row r, column c -- rebuild explicitly to avoid confusion:
        # (the comprehension already yields that layout)
        if rnd < rounds:                                        # MixColumns
            mixed = [0] * 16
            for c in range(4):
                col = state[4 * c:4 * c + 4]
                mixed[4 * c + 0] = (_gf_mul(col[0], 2) ^ _gf_mul(col[1], 3)
                                    ^ col[2] ^ col[3])
                mixed[4 * c + 1] = (col[0] ^ _gf_mul(col[1], 2)
                                    ^ _gf_mul(col[2], 3) ^ col[3])
                mixed[4 * c + 2] = (col[0] ^ col[1]
                                    ^ _gf_mul(col[2], 2)
                                    ^ _gf_mul(col[3], 3))
                mixed[4 * c + 3] = (_gf_mul(col[0], 3) ^ col[1] ^ col[2]
                                    ^ _gf_mul(col[3], 2))
            state[:] = mixed
        add_round_key(rnd)
    return bytes(state)


_GHASH_R = 0xE1000000000000000000000000000000


def _gf128_mul(x, y):
    z, v = 0, y
    for i in range(128):
        if (x >> (127 - i)) & 1:
            z ^= v
        v = (v >> 1) ^ _GHASH_R if v & 1 else v >> 1
    return z


def _ghash(h_int, aad, ciphertext):
    def blocks(data):
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            yield int.from_bytes(chunk.ljust(16, b"\x00"), "big")

    y = 0
    for block in blocks(aad):
        y = _gf128_mul(y ^ block, h_int)
    for block in blocks(ciphertext):
        y = _gf128_mul(y ^ block, h_int)
    lengths = (len(aad) * 8).to_bytes(8, "big") + \
        (len(ciphertext) * 8).to_bytes(8, "big")
    return _gf128_mul(y ^ int.from_bytes(lengths, "big"), h_int)


def _gcm(key, iv, data, aad):
    """CTR-mode transform shared by encrypt/decrypt; returns bytes."""
    if len(iv) != 12:
        raise ValueError("GCM IV must be 12 bytes (96-bit) here")
    out = bytearray()
    counter = 1  # J0 ends in ...0001; first counter block is J0+1
    for i in range(0, len(data), 16):
        counter += 1
        keystream = aes_encrypt_block(
            key, iv + counter.to_bytes(4, "big"))
        chunk = data[i:i + 16]
        out.extend(b ^ k for b, k in zip(chunk, keystream))
    return bytes(out)


def _gcm_tag(key, iv, aad, ciphertext):
    h_int = int.from_bytes(aes_encrypt_block(key, bytes(16)), "big")
    s = _ghash(h_int, aad, ciphertext)
    mask = int.from_bytes(
        aes_encrypt_block(key, iv + (1).to_bytes(4, "big")), "big")
    return (s ^ mask).to_bytes(16, "big")


def aes_gcm_encrypt(key, iv, plaintext, aad=b""):
    """AES-GCM encrypt; returns ciphertext || 16-byte tag (the
    WebCrypto layout). 96-bit IV only."""
    ciphertext = _gcm(key, iv, bytes(plaintext), aad)
    return ciphertext + _gcm_tag(key, iv, bytes(aad), ciphertext)


def aes_gcm_decrypt(key, iv, ciphertext_and_tag, aad=b""):
    """Verify tag (constant-time compare) then decrypt.

    Raises ValueError on any tampering/wrong key -- plaintext is
    never released before the tag checks out.
    """
    data = bytes(ciphertext_and_tag)
    if len(data) < 16:
        raise ValueError("ciphertext too short to contain a GCM tag")
    ciphertext, tag = data[:-16], data[-16:]
    expected = _gcm_tag(key, iv, bytes(aad), ciphertext)
    if not hmac.compare_digest(tag, expected):
        raise ValueError(
            "AES-GCM authentication failed (wrong passphrase or "
            "tampered data)")
    return _gcm(key, iv, ciphertext, aad)


# -- versioned envelope ------------------------------------------------------

ENVELOPE_VERSION = 1
_ALG = "AES-256-GCM"
_KDF = "PBKDF2-HMAC-SHA256"
DEFAULT_PBKDF2_ITERATIONS = 600_000   # OWASP floor for HMAC-SHA256
MIN_PBKDF2_ITERATIONS = 100_000       # encrypt-side floor
MAX_PBKDF2_ITERATIONS = 2_000_000     # decrypt-side DoS cap
_SALT_BYTES, _IV_BYTES, _KEY_BYTES = 16, 12, 32
_MIN_PASSPHRASE = 8


def _passphrase_bytes(passphrase):
    if isinstance(passphrase, str):
        raw = passphrase.encode("utf-8")
    elif isinstance(passphrase, (bytes, bytearray)):
        raw = bytes(passphrase)
    else:
        raise ValueError("passphrase must be str or bytes")
    if len(raw) < _MIN_PASSPHRASE:
        raise ValueError(
            f"passphrase must be at least {_MIN_PASSPHRASE} bytes; "
            "length is a floor, not a strength guarantee")
    return raw


def _b64(raw):
    return base64.b64encode(raw).decode("ascii")


def _unb64(value, field, expected_len=None):
    if not isinstance(value, str):
        raise ValueError(f"envelope field {field!r} must be a string")
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(
            f"envelope field {field!r} is not valid base64") from None
    if expected_len is not None and len(raw) != expected_len:
        raise ValueError(
            f"envelope field {field!r} must decode to "
            f"{expected_len} bytes")
    return raw


def _aad(iterations, salt_b64, iv_b64):
    """Additional authenticated data binding the envelope metadata,
    so alg/kdf/iterations/salt/iv cannot be swapped undetected.
    WEBCRYPTO_JS constructs this exact string."""
    return (f"whole-app-crypto:v{ENVELOPE_VERSION}:{_ALG}:{_KDF}:"
            f"{iterations}:{salt_b64}:{iv_b64}").encode("ascii")


def _derive_key(passphrase_raw, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", passphrase_raw, salt,
                               iterations, dklen=_KEY_BYTES)


def encrypt_bytes(passphrase, plaintext, *,
                  iterations=DEFAULT_PBKDF2_ITERATIONS,
                  salt=None, iv=None):
    """Encrypt bytes into a versioned envelope dict (JSON-ready).

    Fresh random 16-byte salt and 12-byte IV per call (``salt``/``iv``
    injection exists for test vectors only -- reusing an IV under one
    passphrase-derived key destroys GCM confidentiality/authenticity).
    """
    raw_pass = _passphrase_bytes(passphrase)
    if not isinstance(plaintext, (bytes, bytearray)):
        raise ValueError("plaintext must be bytes; see encrypt_text/"
                         "encrypt_json")
    if isinstance(iterations, bool) or not isinstance(iterations, int) \
            or not (MIN_PBKDF2_ITERATIONS <= iterations
                    <= MAX_PBKDF2_ITERATIONS):
        raise ValueError(
            f"iterations must be {MIN_PBKDF2_ITERATIONS}.."
            f"{MAX_PBKDF2_ITERATIONS}")
    salt = secrets.token_bytes(_SALT_BYTES) if salt is None else bytes(salt)
    iv = secrets.token_bytes(_IV_BYTES) if iv is None else bytes(iv)
    if len(salt) != _SALT_BYTES or len(iv) != _IV_BYTES:
        raise ValueError("salt must be 16 bytes and iv 12 bytes")
    key = _derive_key(raw_pass, salt, iterations)
    salt_b64, iv_b64 = _b64(salt), _b64(iv)
    sealed = aes_gcm_encrypt(key, iv, bytes(plaintext),
                             _aad(iterations, salt_b64, iv_b64))
    return {"v": ENVELOPE_VERSION, "alg": _ALG, "kdf": _KDF,
            "iter": iterations, "salt": salt_b64, "iv": iv_b64,
            "ct": _b64(sealed)}


def decrypt_bytes(passphrase, envelope):
    """Decrypt an envelope dict. Raises ValueError on malformed
    envelope, wrong passphrase, or any tampering."""
    raw_pass = _passphrase_bytes(passphrase)
    if not isinstance(envelope, dict):
        raise ValueError("envelope must be a dict")
    if set(envelope) != {"v", "alg", "kdf", "iter", "salt", "iv", "ct"}:
        raise ValueError("envelope fields must be exactly "
                         "v/alg/kdf/iter/salt/iv/ct")
    if envelope["v"] != ENVELOPE_VERSION or envelope["alg"] != _ALG \
            or envelope["kdf"] != _KDF:
        raise ValueError("unsupported envelope version/alg/kdf")
    iterations = envelope["iter"]
    if isinstance(iterations, bool) or not isinstance(iterations, int) \
            or not (1 <= iterations <= MAX_PBKDF2_ITERATIONS):
        raise ValueError("envelope iter out of accepted range")
    salt = _unb64(envelope["salt"], "salt", _SALT_BYTES)
    iv = _unb64(envelope["iv"], "iv", _IV_BYTES)
    sealed = _unb64(envelope["ct"], "ct")
    # AAD is rebuilt from the *canonical* re-encoding, so non-canonical
    # base64 spellings of the same bytes cannot bypass metadata binding.
    key = _derive_key(raw_pass, salt, iterations)
    return aes_gcm_decrypt(key, iv, sealed,
                           _aad(iterations, _b64(salt), _b64(iv)))


def encrypt_text(passphrase, text, **kwargs):
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    return encrypt_bytes(passphrase, text.encode("utf-8"), **kwargs)


def decrypt_text(passphrase, envelope):
    return decrypt_bytes(passphrase, envelope).decode("utf-8")


def encrypt_json(passphrase, value, **kwargs):
    """Encrypt a JSON-serialisable value (e.g. a records list)."""
    return encrypt_text(
        passphrase,
        json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        **kwargs)


def decrypt_json(passphrase, envelope):
    return json.loads(decrypt_text(passphrase, envelope))


def envelope_to_json(envelope):
    return json.dumps(envelope, sort_keys=True, separators=(",", ":"))


def envelope_from_json(text):
    try:
        envelope = json.loads(text)
    except (ValueError, TypeError):
        raise ValueError("envelope is not valid JSON") from None
    if not isinstance(envelope, dict):
        raise ValueError("envelope JSON must be an object")
    return envelope

# The real browser path. Envelope/AAD identical to the Python above, so
# data encrypted in the browser decrypts in Python and vice versa
# (cross-checked in tests via Node's WebCrypto when available).
# Requires a secure context (https or localhost); crypto.subtle is
# undefined otherwise and wholeEncrypt/wholeDecrypt throw clearly.
WEBCRYPTO_JS = r"""
// Whole generated-app encryption at rest (v1 envelope).
// AES-256-GCM, key = PBKDF2-HMAC-SHA256(passphrase, random salt).
// Honest limits: protects localStorage at rest only; XSS in this
// origin while unlocked can read passphrase/plaintext; passphrase
// loss is data loss. Keep the passphrase in memory only.
"use strict";
const WHOLE_CRYPTO = { v: 1, alg: "AES-256-GCM",
  kdf: "PBKDF2-HMAC-SHA256", iter: 600000 };
function wholeB64(bytes) {
  let s = ""; const b = new Uint8Array(bytes);
  for (let i = 0; i < b.length; i += 0x8000)
    s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
  return btoa(s);
}
function wholeUnb64(text) {
  const s = atob(text); const b = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) b[i] = s.charCodeAt(i);
  return b;
}
function wholeAad(iter, saltB64, ivB64) {
  return new TextEncoder().encode(
    "whole-app-crypto:v1:AES-256-GCM:PBKDF2-HMAC-SHA256:" +
    iter + ":" + saltB64 + ":" + ivB64);
}
async function wholeDeriveKey(passphrase, salt, iter) {
  if (!globalThis.crypto || !crypto.subtle)
    throw new Error("WebCrypto unavailable: serve over https or localhost");
  const material = await crypto.subtle.importKey(
    "raw", new TextEncoder().encode(passphrase), "PBKDF2", false,
    ["deriveKey"]);
  return crypto.subtle.deriveKey(
    { name: "PBKDF2", hash: "SHA-256", salt: salt, iterations: iter },
    material, { name: "AES-GCM", length: 256 }, false,
    ["encrypt", "decrypt"]);
}
async function wholeEncrypt(passphrase, plaintext) {
  if (typeof passphrase !== "string" ||
      new TextEncoder().encode(passphrase).length < 8)
    throw new Error("passphrase must be at least 8 bytes");
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const key = await wholeDeriveKey(passphrase, salt, WHOLE_CRYPTO.iter);
  const saltB64 = wholeB64(salt), ivB64 = wholeB64(iv);
  const ct = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv: iv, tagLength: 128,
      additionalData: wholeAad(WHOLE_CRYPTO.iter, saltB64, ivB64) },
    key, new TextEncoder().encode(plaintext));
  return { v: 1, alg: WHOLE_CRYPTO.alg, kdf: WHOLE_CRYPTO.kdf,
           iter: WHOLE_CRYPTO.iter, salt: saltB64, iv: ivB64,
           ct: wholeB64(ct) };
}
async function wholeDecrypt(passphrase, envelope) {
  if (!envelope || envelope.v !== 1 ||
      envelope.alg !== WHOLE_CRYPTO.alg ||
      envelope.kdf !== WHOLE_CRYPTO.kdf ||
      !Number.isInteger(envelope.iter) ||
      envelope.iter < 1 || envelope.iter > 2000000)
    throw new Error("unsupported encryption envelope");
  const salt = wholeUnb64(envelope.salt), iv = wholeUnb64(envelope.iv);
  if (salt.length !== 16 || iv.length !== 12)
    throw new Error("unsupported encryption envelope");
  const key = await wholeDeriveKey(passphrase, salt, envelope.iter);
  // Throws OperationError on wrong passphrase / tampering; callers
  // must surface that as "cannot unlock", never fall back to plaintext.
  const pt = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: iv, tagLength: 128,
      additionalData: wholeAad(envelope.iter,
                               wholeB64(salt), wholeB64(iv)) },
    key, wholeUnb64(envelope.ct));
  return new TextDecoder().decode(pt);
}
""".strip() + "\n"

# ---------------------------------------------------------------------------
# 5. v0.9 encrypted-storage wiring primitives (additions only)
#    Envelope format/AAD above are unchanged, so every envelope made
#    here is readable by decrypt_json and by WEBCRYPTO_JS, and vice
#    versa. whole/storage_js.py builds the browser storage layer and
#    the parts-level Python reference helpers on these.
# ---------------------------------------------------------------------------

_VERIFIER_PLAINTEXT = {"whole": "unlock-check", "v": ENVELOPE_VERSION}
_RECOVERY_PREFIX = "whole-recovery-v1"
# Crockford-ish base32 alphabet (no 0/O/1/I/L confusion) for the
# human-transcribed recovery key. 32 random bytes -> 52 symbols.
_RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ023456789"  # 32 symbols
_COMMON_PASSPHRASES = frozenset({
    "password", "password1", "password123", "12345678", "123456789",
    "qwerty123", "letmein123", "changeme", "whole123", "admin123",
    "iloveyou", "football", "sunshine", "princess", "welcome1",
})


def is_envelope(value):
    """True when ``value`` is shaped exactly like a v1 envelope.

    Shape only: this does not prove the passphrase or that ``ct``
    authenticates. A plaintext JSON object that coincidentally has
    exactly these fields/values is indistinguishable -- callers that
    migrate plaintext must treat envelope-shaped values as ciphertext
    (fail closed) rather than guessing they are plaintext.
    """
    if not isinstance(value, dict):
        return False
    if set(value) != {"v", "alg", "kdf", "iter", "salt", "iv", "ct"}:
        return False
    if value["v"] != ENVELOPE_VERSION or value["alg"] != _ALG \
            or value["kdf"] != _KDF:
        return False
    iterations = value["iter"]
    if isinstance(iterations, bool) or not isinstance(iterations, int) \
            or not (1 <= iterations <= MAX_PBKDF2_ITERATIONS):
        return False
    try:
        _unb64(value["salt"], "salt", _SALT_BYTES)
        _unb64(value["iv"], "iv", _IV_BYTES)
        sealed = _unb64(value["ct"], "ct")
    except ValueError:
        return False
    return len(sealed) >= 16  # at least the GCM tag


def make_verifier_envelope(passphrase, **kwargs):
    """Envelope proving knowledge of ``passphrase`` with no data.

    Stored in plaintext storage metadata so unlock can distinguish
    "wrong passphrase" from "one data part is corrupt" even when the
    app holds zero records. It reveals nothing beyond what any data
    envelope already reveals to an offline guesser.
    """
    return encrypt_json(passphrase, dict(_VERIFIER_PLAINTEXT), **kwargs)


def check_verifier_envelope(passphrase, envelope):
    """True iff ``envelope`` is a verifier for ``passphrase``.

    Returns False (never raises) for a wrong passphrase, a tampered
    envelope, or a non-verifier plaintext: callers fail closed and
    must not distinguish these to the user beyond "cannot unlock".
    """
    try:
        return decrypt_json(passphrase, envelope) == _VERIFIER_PLAINTEXT
    except (ValueError, TypeError):
        return False


def rotate_envelope(old_passphrase, new_passphrase, envelope, **kwargs):
    """Re-encrypt one envelope under a new passphrase.

    All-or-nothing for this envelope: on a wrong old passphrase or
    tampering it raises ValueError and the input envelope is left
    untouched. Fresh salt/IV (unless test vectors inject them).
    """
    value = decrypt_json(old_passphrase, envelope)
    return encrypt_json(new_passphrase, value, **kwargs)


def generate_recovery_key():
    """New high-entropy recovery key, shown to the user exactly once.

    32 bytes from ``secrets`` rendered as grouped base32 symbols with
    a version prefix. Only a wrapped copy of the passphrase (see
    :func:`wrap_passphrase_for_recovery`) is ever stored; the key
    itself is never stored anywhere by Whole.
    """
    raw = secrets.token_bytes(32)
    bits = int.from_bytes(raw, "big")
    symbols = []
    for _ in range(52):  # 52 * 5 bits >= 256 bits
        symbols.append(_RECOVERY_ALPHABET[bits & 31])
        bits >>= 5
    body = "".join(reversed(symbols))
    grouped = "-".join(body[i:i + 4] for i in range(0, len(body), 4))
    return f"{_RECOVERY_PREFIX}.{grouped}"


def normalize_recovery_key(key):
    """Canonical form of a user-typed recovery key.

    Accepts the grouped display form, lower case, and stray spaces;
    raises ValueError on anything that is not a v1 recovery key.
    The canonical form is what wraps/unwraps the passphrase, in both
    Python and the browser snippet.
    """
    if not isinstance(key, str):
        raise ValueError("recovery key must be a string")
    text = key.strip()
    if text.lower().startswith(_RECOVERY_PREFIX + "."):
        text = text[len(_RECOVERY_PREFIX) + 1:]
    body = re.sub(r"[\s-]+", "", text).upper()
    if len(body) != 52 or any(c not in _RECOVERY_ALPHABET for c in body):
        raise ValueError("not a valid Whole recovery key")
    grouped = "-".join(body[i:i + 4] for i in range(0, len(body), 4))
    return f"{_RECOVERY_PREFIX}.{grouped}"


def wrap_passphrase_for_recovery(recovery_key, passphrase, **kwargs):
    """Envelope holding ``passphrase``, openable only by the key.

    This is the entire recovery story: without the passphrase AND
    without this key, stored data is unrecoverable -- by design.
    Rotating the passphrase invalidates an existing wrap unless the
    recovery key is presented again to re-wrap (it is not retained).
    """
    _passphrase_bytes(passphrase)  # validate before wrapping
    return encrypt_json(normalize_recovery_key(recovery_key),
                        {"whole": "recovery-wrap", "v": ENVELOPE_VERSION,
                         "passphrase": passphrase}, **kwargs)


def unwrap_passphrase_with_recovery(recovery_key, envelope):
    """Recover the passphrase from a recovery wrap envelope.

    Raises ValueError on a wrong/malformed key or a tampered/non-wrap
    envelope. The returned passphrase is a secret: use it to unlock,
    then drop the reference; never store or log it.
    """
    value = decrypt_json(normalize_recovery_key(recovery_key), envelope)
    if not isinstance(value, dict) \
            or value.get("whole") != "recovery-wrap" \
            or value.get("v") != ENVELOPE_VERSION \
            or not isinstance(value.get("passphrase"), str):
        raise ValueError("envelope is not a recovery wrap")
    _passphrase_bytes(value["passphrase"])
    return value["passphrase"]


def passphrase_strength(passphrase):
    """Honest, local strength hint: ``{score 0..4, label, hints}``.

    Length-first (the only thing PBKDF2 cannot fix is a short or
    guessable passphrase). This is a hint for the set-passphrase UI,
    not a security proof and not a block beyond the 8-byte floor in
    :func:`encrypt_bytes`. Mirrored by the browser snippet.
    """
    text = passphrase if isinstance(passphrase, str) else ""
    hints = []
    if len(text.encode("utf-8")) < _MIN_PASSPHRASE:
        return {"score": 0, "label": "too short",
                "hints": ["Use at least 8 characters; a short "
                          "sentence you can remember is stronger "
                          "than a short complex password."]}
    score = 1
    if len(text) >= 12:
        score += 1
    if len(text) >= 20:
        score += 1
    classes = sum(bool(re.search(pattern, text)) for pattern in
                   (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]"))
    if classes >= 3 and len(text) >= 12:
        score += 1
    if text.lower() in _COMMON_PASSPHRASES or len(set(text)) <= 3:
        score = min(score, 1)
        hints.append("This is a commonly guessed passphrase; "
                     "choose something only you would say.")
    if len(text) < 12:
        hints.append("Longer is stronger: 12+ characters, ideally "
                     "a phrase, beats symbols in a short password.")
    score = max(1, min(4, score))
    label = {1: "weak", 2: "fair", 3: "good", 4: "strong"}[score]
    return {"score": score, "label": label, "hints": hints}
